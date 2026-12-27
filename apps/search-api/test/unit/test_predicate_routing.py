"""unit 层：意图路由谓词化 + 落地寒暄 grounded Phase 1a（REQ-080 / ADR-027）。

钉住的语义（契约冻结面 = nacos-config.md v1.82 / api.md v1.70 / PRD §14）：
- LLM 面谓词承载=**单枚举字段 `utterance_type`**（四值 `question|request|statement|
  statement_claim`，schema 首位、缺省 `question`=让权 LLM→派生 `(True, False)`）；
  两谓词 `has_request`/`external_claim` 由纯函数 `derive_predicates` 代码派生
  （light/decision 两路单一事实源）；`RewriteSlimOutput` 零变更（复用 queries[0]）。
- 代码单点仲裁纯函数 `resolve_search_strategy`（策略唯一权威出口）：路由表逐格
  真值表（签名/真值表本批零变更）；仲裁开关缺省 false = 旁路（LLM strategy 重新
  权威，谓词与候选照常留痕 = shadow 观测载体）；`!has_request` 轮结构上不可达
  web/verify 全量扇出；LLM 输出 `search_strategy` 非法值/`grounded` 一律先按既有
  回落规则（web）归一，与谓词矛盾时以谓词为准。
- 三出口（`_success_update` / `_decision_update` / `_decision_slim_update`）接线；
  answerable 按最终策略对齐（`align_answerable` 增 grounded → false 分支）。
- `stage(rewrite,done).extra` 四可省键：`has_request`/`external_claim`（派生值；仅
  LLM 输出含 `utterance_type` 字段时携带——旧教形零键，与 pydantic 缺省值区分）、
  `grounded_candidate`/`claim_query`（候选轮携带；非候选零键、不置 null）。
- 内置 `rewrite_full.txt` 内嵌 schema 串单枚举键位于首位（与 `RewriteOutput`
  pydantic schema 同形锁）——零谓词教学（谓词定义唯一落点=`common.type_rules`）。
- decision 面：`questions_json` 一道 choice 题 `utterance_type` 解析（缺失/低置信/
  枚举外→保守缺省 question→派生 true/false）；`search_strategy` choice 选项仍四值、
  不含 grounded（LLM 面四值 / state 面五值口径）。
"""

import copy
import json
from typing import Any

import pytest

from app.agent import decision_client
from app.agent.decision_client import DecisionOutcome, DecisionParams, parse_answers
from app.agent.nodes import fast_rewrite
from app.agent.nodes.fast_rewrite import (
    ResolvedSearchStrategy,
    RewriteOutput,
    RewriteSlimOutput,
    _predicate_trace_extra,
    resolve_search_strategy,
    rewrite,
)

#: 契约默认 type_query_map（nacos-config §3 初值）
_TYPE_QUERY_MAP: dict[str, list[int]] = {
    "factoid": [1, 2],
    "list": [2, 3],
    "comparison": [2, 4],
    "multi_facet": [3, 4],
    "temporal": [2, 3],
    "how_to": [1, 2],
    "navigational": [1, 1],
    "other": [2, 3],
}

_SPEC_BASE: dict[str, Any] = {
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


def _spec_with_switch(enabled: Any = None) -> dict[str, Any]:
    """spec 快照构造：enabled=None=键缺失（缺省 false 形态）；True/False=显式键。"""
    spec = copy.deepcopy(_SPEC_BASE)
    if enabled is not None:
        spec["fast"]["predicate_routing_enabled"] = enabled
    return spec


def _state(spec: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    return {
        "query": "我们上周刚去了三亚",
        "query_lang": "zh",
        "messages": [],
        "spec": spec,
        **overrides,
    }


#: 旧教形成功 fixture（无两谓词字段——G3 存量形态）
_BASE_OUTPUT: dict[str, Any] = {
    "queries": ["pgvector Milvus 选型对比", "pgvector vs Milvus 性能"],
    "query_type": "comparison",
    "answerable_from_knowledge": False,
    "search_strategy": "web",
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
        if not self.script:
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

    def with_structured_output(
        self, schema: Any, *, method: str | None = None, **kw: Any
    ) -> _FakeChain:
        self.schema_seen = schema
        self.method_seen = method
        return self._chain


def _install(
    monkeypatch: pytest.MonkeyPatch, chain: _FakeChain
) -> tuple[_FakeModel, list[tuple[str, str, dict[str, Any]]]]:
    """注入模型假体 + stage 发射记录器；返回 (假模型, stage 记录)。"""
    model = _FakeModel(chain)
    monkeypatch.setattr(fast_rewrite, "build_light_model", lambda m: model)
    emitted: list[tuple[str, str, dict[str, Any]]] = []
    monkeypatch.setattr(
        fast_rewrite, "emit_stage", lambda key, status, **kw: emitted.append((key, status, kw))
    )
    return model, emitted


def _config() -> dict[str, Any]:
    return {
        "configurable": {
            "thread_id": "th-1",
            "turn_id": "t-1",
            "model_mapping": {"light": "qwen3.5-4b-ollama"},
        }
    }


# ==== 1. 仲裁纯函数真值表（PRD §14.2.1 路由表逐格）====

_LLM_FACE = ("direct", "verify", "web", "recall")
_LLM_STRATEGIES = (*_LLM_FACE, "grounded", "illegal")
_TRUTH_TABLE_CASES = [
    pytest.param(
        has_request,
        external_claim,
        llm_strategy,
        enabled,
        grounded_enabled,
        id=(
            f"h{int(has_request)}-e{int(external_claim)}-{llm_strategy}-"
            f"sw{int(enabled)}-g{int(grounded_enabled)}"
        ),
    )
    for has_request in (True, False)
    for external_claim in (True, False)
    for llm_strategy in _LLM_STRATEGIES
    for enabled in (True, False)
    for grounded_enabled in (True, False)
]


def _expected_truth_table(
    has_request: bool,
    external_claim: bool,
    llm_strategy: str,
    *,
    predicate_routing_enabled: bool,
    grounded_enabled: bool,
) -> str:
    """路由表独立参照实现（不调用被测函数——防自证）。"""
    llm_effective = llm_strategy if llm_strategy in _LLM_FACE else "web"
    if not predicate_routing_enabled:
        return llm_effective
    if has_request:
        return llm_effective
    if not external_claim:
        return "direct"
    return "grounded" if grounded_enabled else "direct"


@pytest.mark.parametrize(
    (
        "has_request",
        "external_claim",
        "llm_strategy",
        "predicate_routing_enabled",
        "grounded_enabled",
    ),
    _TRUTH_TABLE_CASES,
)
def test_resolve_search_strategy_truth_table(
    has_request: bool,
    external_claim: bool,
    llm_strategy: str,
    predicate_routing_enabled: bool,
    grounded_enabled: bool,
) -> None:
    """真值表逐格：谓词 × LLM 策略 × 仲裁开关 × grounded 闸 全组合。"""
    assert (
        resolve_search_strategy(
            has_request,
            external_claim,
            llm_strategy,
            predicate_routing_enabled=predicate_routing_enabled,
            grounded_enabled=grounded_enabled,
        )
        == _expected_truth_table(
            has_request,
            external_claim,
            llm_strategy,
            predicate_routing_enabled=predicate_routing_enabled,
            grounded_enabled=grounded_enabled,
        )
    )


def test_predicate_routing_switch_defensive_defaults() -> None:
    """开关读取防御式缺省：spec/节/键缺失、非严格 True 一律 False（缺省 false 灰度
    安全）；兼容 Mapping 与属性载体对象；Phase 1 grounded 闸恒 False。"""
    from types import SimpleNamespace

    from app.agent.nodes.fast_rewrite import (
        _grounded_enabled,
        _predicate_routing_enabled,
    )

    assert _predicate_routing_enabled(None) is False
    assert _predicate_routing_enabled({}) is False
    assert _predicate_routing_enabled({"fast": {}}) is False
    assert (
        _predicate_routing_enabled({"fast": {"predicate_routing_enabled": False}})
        is False
    )
    assert (
        _predicate_routing_enabled({"fast": {"predicate_routing_enabled": "true"}})
        is False
    )
    assert (
        _predicate_routing_enabled({"fast": {"predicate_routing_enabled": 1}})
        is False
    )
    assert (
        _predicate_routing_enabled({"fast": {"predicate_routing_enabled": True}})
        is True
    )
    assert (
        _predicate_routing_enabled(
            SimpleNamespace(fast=SimpleNamespace(predicate_routing_enabled=True))
        )
        is True
    )
    assert (
        _predicate_routing_enabled(
            SimpleNamespace(fast=SimpleNamespace(predicate_routing_enabled=False))
        )
        is False
    )
    # Phase 1 grounded 闸恒 False（spec.grounded 节 Phase 2 才存在——本段喂死 False）
    assert _grounded_enabled({"grounded": {"enabled": True}}) is False
    assert _grounded_enabled({}) is False


def test_resolve_search_strategy_return_alias_has_five_values() -> None:
    """返回类型=五值 Literal 别名（含 grounded）；LLM 面 SearchStrategy 仍四值。"""
    import typing

    assert typing.get_args(ResolvedSearchStrategy) == (
        "direct",
        "verify",
        "web",
        "recall",
        "grounded",
    )
    assert typing.get_args(fast_rewrite.SearchStrategy) == ("direct", "verify", "web", "recall")


def test_predicate_wins_over_llm_web_when_switch_on() -> None:
    """谓词矛盾（has_request=false ∧ strategy=web）以谓词为准：direct；陈述句零全量扇出。"""
    assert (
        resolve_search_strategy(
            False,
            False,
            "web",
            predicate_routing_enabled=True,
            grounded_enabled=False,
        )
        == "direct"
    )


def test_grounded_gate_off_downgrades_candidate_to_direct() -> None:
    """!has_request ∧ external_claim ∧ 闸关（缺省）→ direct（候选降级）。"""
    assert (
        resolve_search_strategy(
            False,
            True,
            "web",
            predicate_routing_enabled=True,
            grounded_enabled=False,
        )
        == "direct"
    )


def test_grounded_gate_on_emits_grounded() -> None:
    """!has_request ∧ external_claim ∧ 两闸开 → grounded（state 面第五值）。"""
    assert (
        resolve_search_strategy(
            False,
            True,
            "web",
            predicate_routing_enabled=True,
            grounded_enabled=True,
        )
        == "grounded"
    )


def test_switch_off_bypasses_arbitration_regardless_of_predicates() -> None:
    """仲裁开关关（缺省）→ 旁路：策略=LLM 值（谓词留痕仍照常——调用方职责）。"""
    assert (
        resolve_search_strategy(
            False,
            False,
            "verify",
            predicate_routing_enabled=False,
            grounded_enabled=False,
        )
        == "verify"
    )
    # 即使 grounded 闸开，仲裁开关关 → grounded 不可达（两闸相与）
    assert (
        resolve_search_strategy(
            False,
            True,
            "web",
            predicate_routing_enabled=False,
            grounded_enabled=True,
        )
        == "web"
    )


def test_llm_grounded_value_not_llm_output_normalized_then_arbitrated() -> None:
    """LLM 输出 grounded/非法值先按既有回落规则（web）归一，再进仲裁。"""
    assert (
        resolve_search_strategy(
            True,
            False,
            "grounded",
            predicate_routing_enabled=True,
            grounded_enabled=True,
        )
        == "web"
    )
    assert (
        resolve_search_strategy(
            True,
            False,
            "bogus",
            predicate_routing_enabled=False,
            grounded_enabled=False,
        )
        == "web"
    )


# ==== 2. RewriteOutput 单枚举谓词承载（缺省 question=让权 LLM）与 RewriteSlimOutput 零变更 ====

#: derive_predicates 真值表（nacos-config §1 v1.82——四值 + 缺失/非法保守侧）
_DERIVE_PREDICATES_CASES = [
    pytest.param("statement_claim", (False, True), id="statement_claim"),
    pytest.param("statement", (False, False), id="statement"),
    pytest.param("question", (True, False), id="question"),
    pytest.param("request", (True, False), id="request"),
    pytest.param(None, (True, False), id="none"),
    pytest.param("claim", (True, False), id="illegal-claim"),
    pytest.param(True, (True, False), id="illegal-bool"),
    pytest.param("", (True, False), id="illegal-empty"),
]


@pytest.mark.parametrize(("utterance_type", "expected"), _DERIVE_PREDICATES_CASES)
def test_derive_predicates_truth_table(
    utterance_type: Any, expected: tuple[bool, bool]
) -> None:
    """`derive_predicates` 表驱动真值表（decision_client 单一事实源，light/decision
    两路共用；缺失/非法 → 保守 (True, False)）。`fast_rewrite` 导出同一函数对象。"""
    assert decision_client.derive_predicates(utterance_type) == expected
    assert fast_rewrite.derive_predicates(utterance_type) == expected
    # P3-1：单一事实源对象同一性（re-export 而非副本；拆出第二实现即红）
    assert fast_rewrite.derive_predicates is decision_client.derive_predicates


def test_utterance_type_literal_four_values() -> None:
    """`UtteranceType` 四值 Literal（question/request/statement/statement_claim）。"""
    import typing

    expected = ("question", "request", "statement", "statement_claim")
    assert typing.get_args(decision_client.UtteranceType) == expected
    assert typing.get_args(fast_rewrite.UtteranceType) == expected
    # P3-1：单一事实源对象同一性（同 derive_predicates）
    assert fast_rewrite.UtteranceType is decision_client.UtteranceType


def test_rewrite_output_predicate_defaults_and_presence() -> None:
    """字段缺失 → 缺省 utterance_type="question"（派生 has_request=True /
    external_claim=False，让权 LLM）；model_fields_set 可判字段在场（留痕零键 vs
    有键的口径源）；四值显式各验一次在场；字段位于 schema 首位（queries 之前）。"""
    parsed = RewriteOutput(
        queries=["q"], query_type="other", answerable_from_knowledge=False
    )
    assert parsed.utterance_type == "question"
    assert "utterance_type" not in parsed.model_fields_set
    assert decision_client.derive_predicates(parsed.utterance_type) == (True, False)

    for value in ("question", "request", "statement", "statement_claim"):
        explicit = RewriteOutput.model_validate(
            {
                **_BASE_OUTPUT,
                "queries": ["q"],
                "query_type": "other",
                "utterance_type": value,
            }
        )
        assert explicit.utterance_type == value
        assert "utterance_type" in explicit.model_fields_set
    assert next(iter(RewriteOutput.model_fields)) == "utterance_type"


def test_rewrite_slim_output_zero_change() -> None:
    """RewriteSlimOutput 零变更（复用 queries[0]，N4 钉字）：无谓词承载字段。"""
    assert "utterance_type" not in RewriteSlimOutput.model_fields


# ==== 3. 内置 rewrite_full.txt schema 同形锁（单枚举键首位）====


def _embedded_rewrite_schema_line(template: str) -> str:
    for line in template.splitlines():
        stripped = line.strip()
        if stripped.startswith('{"utterance_type"'):
            return stripped
    raise AssertionError("rewrite_full.txt 未找到内嵌输出 schema 串（utterance_type 首位）")


def test_rewrite_full_embedded_schema_matches_pydantic_schema() -> None:
    """内置 rewrite_full.txt 内嵌 schema 串**有序键列表** ≡ RewriteOutput
    .model_json_schema properties 有序键列表（两侧任一先变即红）+ 单枚举片段在场
    + 首位键为 utterance_type。"""
    template = fast_rewrite._load_full_rewrite_template()
    schema_line = _embedded_rewrite_schema_line(template)
    assert '"search_strategy":"direct|verify|web|recall"' in schema_line
    embedded = json.loads(schema_line)
    pydantic_props = list(RewriteOutput.model_json_schema()["properties"])
    assert list(embedded) == pydantic_props
    assert list(embedded)[0] == "utterance_type"
    assert embedded["utterance_type"] == "question|request|statement|statement_claim"


def test_rewrite_full_schema_carries_single_utterance_enum_literal() -> None:
    """schema 串与 pydantic 同形增量（v1.82）：单枚举键管道串在场、零谓词教学——
    `utterance_type` 恰 schema 串一处；两旧布尔键零出现；含 statement 字样的行只有
    schema 行；`{{type_rules}}` 占位符仍恰 1 个。"""
    template = fast_rewrite._load_full_rewrite_template()
    assert '"utterance_type":"question|request|statement|statement_claim"' in template
    assert template.count("utterance_type") == 1
    assert "has_request" not in template
    assert "external_claim" not in template
    statement_lines = [line for line in template.splitlines() if "statement" in line]
    assert len(statement_lines) == 1
    assert '"utterance_type"' in statement_lines[0]
    assert template.count("{{type_rules}}") == 1


# ==== 4. 三出口接线 + stage(rewrite,done).extra 留痕（G3 / 开关两态 / 候选）====


async def test_g3_old_prompt_without_predicate_fields_zero_behavior(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G3：旧提示词（LLM 输出不含 utterance_type）+ 键缺失（缺省 false）→
    utterance_type 取缺省 question（派生 true/false）→ 策略=LLM strategy、
    extra 零谓词键/零候选键，逐字节现状。"""
    chain = _FakeChain([dict(_BASE_OUTPUT)])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite(_state(_spec_with_switch(None)), _config())

    assert update["search_strategy"] == "web"
    assert emitted[-1][2]["extra"] == {"strategy": "web"}


async def test_g3_old_prompt_switch_on_defaults_defer_to_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G3：旧提示词（无 utterance_type 字段）→ 缺省 question → 派生
    has_request=True/external_claim=False 让权 LLM——即使仲裁开关开，策略仍=
    LLM strategy（web 与谓词驱动 direct 可区分，自证让权 LLM），extra 零谓词键。"""
    chain = _FakeChain([
        {**_BASE_OUTPUT, "search_strategy": "web"}
    ])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite(_state(_spec_with_switch(True)), _config())

    assert update["search_strategy"] == "web"
    assert emitted[-1][2]["extra"] == {"strategy": "web"}


async def test_switch_missing_bypasses_arbitration_but_traces_predicates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """键缺失=按 false（缺省）：纯陈述句 LLM strategy=web → 旁路仍 web；谓词与候选
    判定照常落 extra（shadow 观测载体）。"""
    chain = _FakeChain([
        {
            **_BASE_OUTPUT,
            "queries": ["我们上周刚去了三亚"],
            "query_type": "other",
            "search_strategy": "web",
            "utterance_type": "statement",
        }
    ])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite(_state(_spec_with_switch(None)), _config())

    assert update["search_strategy"] == "web"
    extra = emitted[-1][2]["extra"]
    assert extra == {
        "strategy": "web",
        "has_request": False,
        "external_claim": False,
    }


async def test_switch_explicit_false_same_as_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """显式 false 同缺省：仲裁旁路，谓词留痕照常。"""
    chain = _FakeChain([
        {
            **_BASE_OUTPUT,
            "queries": ["我们上周刚去了三亚"],
            "query_type": "other",
            "search_strategy": "web",
            "utterance_type": "statement",
        }
    ])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite(_state(_spec_with_switch(False)), _config())

    assert update["search_strategy"] == "web"
    assert emitted[-1][2]["extra"]["has_request"] is False
    assert "grounded_candidate" not in emitted[-1][2]["extra"]


async def test_switch_true_statement_no_claim_routes_direct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """开关 true + !has_request ∧ !external_claim → direct（answerable 强制 false）。"""
    chain = _FakeChain([
        {
            **_BASE_OUTPUT,
            "queries": ["我们上周刚去了三亚"],
            "query_type": "other",
            "answerable_from_knowledge": True,
            "search_strategy": "web",
            "utterance_type": "statement",
        }
    ])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite(_state(_spec_with_switch(True)), _config())

    assert update["search_strategy"] == "direct"
    assert update["answerable_from_knowledge"] is False
    extra = emitted[-1][2]["extra"]
    assert extra == {
        "strategy": "direct",
        "has_request": False,
        "external_claim": False,
        "llm_strategy": "web",
    }


async def test_switch_true_statement_with_claim_gate_off_traces_candidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """开关 true + !has_request ∧ external_claim ∧ grounded 闸关（Phase 1 恒态）→
    候选降级 direct + 留痕 grounded_candidate/claim_query（不置 null）。"""
    chain = _FakeChain([
        {
            **_BASE_OUTPUT,
            "queries": ["苏州 今天 气温 实况", "苏州 今天 天气 怎么样"],
            "query_type": "other",
            "search_strategy": "web",
            "utterance_type": "statement_claim",
        }
    ])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite(_state(_spec_with_switch(True)), _config())

    assert update["search_strategy"] == "direct"
    extra = emitted[-1][2]["extra"]
    assert extra == {
        "strategy": "direct",
        "has_request": False,
        "external_claim": True,
        "llm_strategy": "web",
        "grounded_candidate": True,
        "claim_query": "苏州 今天 气温 实况",
    }


async def test_candidate_traced_even_when_switch_off_shadow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """仲裁开关关（shadow 观测态）：候选判定照常留痕（LLM strategy 权威）。"""
    chain = _FakeChain([
        {
            **_BASE_OUTPUT,
            "queries": ["苏州 今天 气温 实况"],
            "query_type": "other",
            "search_strategy": "web",
            "utterance_type": "statement_claim",
        }
    ])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite(_state(_spec_with_switch(None)), _config())

    assert update["search_strategy"] == "web"
    extra = emitted[-1][2]["extra"]
    assert extra["grounded_candidate"] is True
    assert extra["claim_query"] == "苏州 今天 气温 实况"
    assert "llm_strategy" not in extra  # 仲裁旁路未改写策略 → 零键


async def test_has_request_true_carries_predicates_but_no_candidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """question 分支（混合句按疑问归类）：LLM strategy 权威；派生谓词键在场
    （has_request=True ∧ external_claim 恒 False——不自洽组合结构性不可达）、
    零候选键。"""
    chain = _FakeChain([
        {
            **_BASE_OUTPUT,
            "queries": ["苏州 今天 气温"],
            "query_type": "factoid",
            "search_strategy": "web",
            "utterance_type": "question",
        }
    ])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite(_state(_spec_with_switch(True)), _config())

    assert update["search_strategy"] == "web"
    extra = emitted[-1][2]["extra"]
    assert extra == {
        "strategy": "web",
        "has_request": True,
        "external_claim": False,
    }
    assert "grounded_candidate" not in extra
    assert "claim_query" not in extra


def test_predicate_trace_missing_fields_zero_keys_no_null() -> None:
    """缺字段=零键（不置 null）；候选需 claim_query 非空（空表/空串→非候选）。"""
    assert _predicate_trace_extra(
        {"rewritten_queries": ["q"]}, has_request=None, external_claim=None
    ) == {}
    partial = _predicate_trace_extra(
        {"rewritten_queries": ["q"]}, has_request=False, external_claim=None
    )
    assert partial == {"has_request": False}  # 缺字段=零键（不伪造 external_claim）
    assert "grounded_candidate" not in partial
    empty_list = _predicate_trace_extra(
        {"rewritten_queries": []}, has_request=False, external_claim=True
    )
    assert empty_list == {"has_request": False, "external_claim": True}
    empty_str = _predicate_trace_extra(
        {"rewritten_queries": [""]}, has_request=False, external_claim=True
    )
    assert empty_str == {"has_request": False, "external_claim": True}
    candidate = _predicate_trace_extra(
        {"rewritten_queries": [" 苏州 今天 气温 "]}, has_request=False, external_claim=True
    )
    assert candidate == {
        "has_request": False,
        "external_claim": True,
        "grounded_candidate": True,
        "claim_query": "苏州 今天 气温",
    }


async def test_repair_feedback_path_traces_predicates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """修复回喂路径留痕：首调用校验失败 → 修复输出带谓词字段 → extra 谓词键在场
    （锁 `_light_full_phase` 修复成功分支的留痕接线——删掉该行应红）。"""
    from langchain_core.exceptions import OutputParserException

    chain = _FakeChain([
        OutputParserException("bad"),
        {
            **_BASE_OUTPUT,
            "queries": ["我们上周刚去了三亚"],
            "query_type": "other",
            "search_strategy": "web",
            "utterance_type": "statement",
        },
    ])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite(_state(_spec_with_switch(True)), _config())

    assert update["search_strategy"] == "direct"
    assert emitted[-1][2]["extra"] == {
        "strategy": "direct",
        "has_request": False,
        "external_claim": False,
        "llm_strategy": "web",
    }


async def test_grounded_mapped_to_direct_at_wiring_state_four_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """grounded→direct 映射死分支（Phase 1 闸恒 False 不可达——monkeypatch 打开锁
    映射行）：仲裁返回 grounded → 接线处映射 direct（state 侧恒四值）+ 候选留痕在场。"""
    chain = _FakeChain([
        {
            **_BASE_OUTPUT,
            "queries": ["苏州 今天 气温 实况"],
            "query_type": "other",
            "search_strategy": "web",
            "utterance_type": "statement_claim",
        }
    ])
    _, emitted = _install(monkeypatch, chain)
    monkeypatch.setattr(fast_rewrite, "_grounded_enabled", lambda spec: True)

    update = await rewrite(_state(_spec_with_switch(True)), _config())

    assert update["search_strategy"] == "direct"
    assert update["search_strategy"] in ("direct", "verify", "web", "recall")
    assert emitted[-1][2]["extra"] == {
        "strategy": "direct",
        "has_request": False,
        "external_claim": True,
        "llm_strategy": "web",
        "grounded_candidate": True,
        "claim_query": "苏州 今天 气温 实况",
    }


async def test_fallback_paths_still_web_and_zero_predicate_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """两兜底路径 strategy=web 不变 + 零谓词/候选键（LLM 输出未成形）。"""
    from langchain_core.exceptions import OutputParserException

    chain = _FakeChain([OutputParserException("bad"), OutputParserException("bad again")])
    _, emitted = _install(monkeypatch, chain)
    update = await rewrite(_state(_spec_with_switch(True)), _config())
    assert update["search_strategy"] == "web"
    assert emitted[-1][2]["extra"] == {"strategy": "web", "fallback": "mechanism"}

    chain2 = _FakeChain([RuntimeError("boom"), RuntimeError("boom")])
    _, emitted2 = _install(monkeypatch, chain2)
    update2 = await rewrite(_state(_spec_with_switch(True)), _config())
    assert update2["search_strategy"] == "web"
    assert emitted2[-1][2]["extra"] == {"strategy": "web", "fallback": "degraded"}


# ==== 5. answerable 对齐增 grounded → false 分支 ====


def test_align_answerable_grounded_branch() -> None:
    """grounded → False（Phase 1 纯函数完备性；既有分支零回归）。"""
    assert decision_client.align_answerable("grounded", True) is False
    assert decision_client.align_answerable("grounded", False) is False
    assert fast_rewrite._aligned_answerable("grounded", True) is False
    # 既有四值分支零回归
    assert decision_client.align_answerable("verify", False) is True
    assert decision_client.align_answerable("direct", True) is False
    assert decision_client.align_answerable("recall", True) is False
    assert decision_client.align_answerable("web", True) is True
    assert decision_client.align_answerable("web", False) is False


# ==== 6. decision_client：两谓词 noul 题解析（缺失→保守缺省）====


def _choice(value: str, confidence: float = 0.9) -> dict[str, Any]:
    return {
        "type": "choice",
        "choice": value,
        "confidence": confidence,
        "probabilities": {value: confidence},
    }


def test_parse_answers_predicates_choice_high_confidence_decision() -> None:
    """utterance_type choice 题：枚举内且 confidence ≥ floor → decision（LLM 实际
    作答），两谓词经派生属性取得（source=decision）。"""
    outcome = parse_answers(
        {
            "query_type": _choice("other"),
            "search_strategy": _choice("direct"),
            "utterance_type": _choice("statement_claim", 0.9),
        },
        confidence_floor=0.5,
    )
    assert outcome.utterance_type == "statement_claim"
    assert outcome.utterance_type_source == "decision"
    assert outcome.has_request is False
    assert outcome.external_claim is True
    assert outcome.extra_observation["decision_source_fields"]["utterance_type"] == "decision"
    assert outcome.extra_observation["confidence"]["utterance_type"] == pytest.approx(0.9)


def test_parse_answers_predicates_low_confidence_conservative() -> None:
    """choice confidence < floor → utterance_type=None + source=conservative →
    保守派生 (True, False)（不伪造为 LLM 输出）。"""
    outcome = parse_answers(
        {"utterance_type": _choice("statement", 0.49)}, confidence_floor=0.5
    )
    assert outcome.utterance_type is None
    assert outcome.utterance_type_source == "conservative"
    assert outcome.has_request is True
    assert outcome.external_claim is False


def test_parse_answers_predicates_missing_or_illegal_conservative() -> None:
    """题缺失/枚举外/形态非法 → utterance_type=None + source=conservative；
    保守派生 has_request=True / external_claim=False（旧教题面零键留痕口径）。"""
    outcome = parse_answers({"query_type": _choice("other")}, confidence_floor=0.5)
    assert outcome.utterance_type is None
    assert outcome.utterance_type_source == "conservative"
    assert outcome.has_request is True
    assert outcome.external_claim is False
    assert outcome.extra_observation["decision_source_fields"]["utterance_type"] == "conservative"

    for bad in (
        _choice("claim", 0.99),  # 枚举外
        {"type": "choice", "choice": "statement", "confidence": True},  # bool 置信
        {"type": "choice", "choice": "statement"},  # 缺 confidence
        "statement",
        None,
    ):
        malformed = parse_answers(
            {"utterance_type": bad}, confidence_floor=0.5
        )
        assert malformed.utterance_type is None
        assert malformed.utterance_type_source == "conservative"
        assert malformed.has_request is True
        assert malformed.external_claim is False


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("question", (True, False)),
        ("request", (True, False)),
        ("statement", (False, False)),
        ("statement_claim", (False, True)),
    ],
)
def test_parse_answers_predicates_four_values_derived_properties(
    value: str, expected: tuple[bool, bool]
) -> None:
    """四种 utterance_type 经 outcome.has_request/.external_claim 只读派生属性取得
    正确两谓词（source=decision）。"""
    outcome = parse_answers(
        {"utterance_type": _choice(value, 0.9)}, confidence_floor=0.5
    )
    assert outcome.utterance_type == value
    assert outcome.utterance_type_source == "decision"
    assert (outcome.has_request, outcome.external_claim) == expected


@pytest.mark.parametrize(
    "bad_probability",
    [float("nan"), float("inf"), float("-inf"), -0.3, 1.5, 10**400],
    ids=["nan", "+inf", "-inf", "negative", "gt_one", "huge_int"],
)
def test_parse_answers_answerable_noul_invalid_probability_conservative(
    bad_probability: float,
) -> None:
    """P2-2（answerable 题仍为 noul，_noul_answer 保留）：概率须有限且 ∈ [0, 1]
    （json.loads 默认接受 NaN/Infinity）——非有限/越界按形态非法走保守缺省。"""
    answers = {"answerable": {"type": "noul", "noul": bad_probability}}
    outcome = parse_answers(answers, confidence_floor=0.5)
    assert outcome.answerable is False
    assert outcome.answerable_source == "conservative"


def test_parse_answers_search_strategy_grounded_not_llm_output() -> None:
    """LLM 面 search_strategy 枚举四值不动：choice=grounded 按枚举外值回落 web。"""
    outcome = parse_answers(
        {"search_strategy": _choice("grounded", 0.99)}, confidence_floor=0.5
    )
    assert outcome.search_strategy == "web"
    assert outcome.search_strategy_source == "conservative"


def test_search_strategy_llm_face_literal_unchanged() -> None:
    """LLM 面四值 Literal 不变（grounded 不入 LLM 面枚举——state 面五值口径）。"""
    import typing

    from app.agent.state import SearchStrategy as StateSearchStrategy

    assert typing.get_args(StateSearchStrategy) == ("direct", "verify", "web", "recall")
    annotation = RewriteOutput.model_fields["search_strategy"].annotation
    assert typing.get_args(annotation) == ("direct", "verify", "web", "recall")


# ==== 7. decision 路径三出口接线（_decision_update / _decision_slim_update）====


def _decision_outcome(
    *,
    search_strategy: str = "direct",
    query_type: str = "other",
    answerable: bool = False,
    utterance_type: str | None = None,
    utterance_type_source: str = "conservative",
) -> DecisionOutcome:
    return DecisionOutcome(
        query_type=query_type,
        query_type_source="decision",
        search_strategy=search_strategy,
        search_strategy_source="decision",
        answerable=answerable,
        safety_shadow="none",
        utterance_type=utterance_type,
        utterance_type_source=utterance_type_source,
    )


def _install_decision(
    monkeypatch: pytest.MonkeyPatch,
    chain: _FakeChain,
    outcome: DecisionOutcome,
) -> tuple[_FakeModel, list[tuple[str, str, dict[str, Any]]]]:
    model, emitted = _install(monkeypatch, chain)

    async def _fake_run_decision(**kwargs: Any) -> DecisionOutcome:
        return outcome

    params = DecisionParams(
        alias="decision-model",
        questions=decision_client.load_questions(),
        confidence_floor=0.5,
        timeout_ms=1000,
        shadow=False,
    )
    monkeypatch.setattr(fast_rewrite, "run_decision", _fake_run_decision)
    monkeypatch.setattr(
        fast_rewrite, "resolve_decision_params", lambda mapping, questions=None: params
    )
    return model, emitted


async def test_decision_direct_branch_applies_arbitration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """decision direct/recall 分支出口仲裁：recall 标签 + utterance_type=statement
    （派生 has_request=false）→ 谓词为准 direct；谓词留痕（source=decision）在场；
    零候选（rewritten_queries 空表）。"""
    chain = _FakeChain([])  # 零 light 调用（direct/recall 分支省 light）
    outcome = _decision_outcome(
        search_strategy="recall",
        utterance_type="statement",
        utterance_type_source="decision",
    )
    model, emitted = _install_decision(monkeypatch, chain, outcome)

    update = await rewrite(_state(_spec_with_switch(True)), _config())

    assert model.schema_seen is None  # 未建 light 链
    assert update["search_strategy"] == "direct"
    assert update["rewritten_queries"] == []
    extra = emitted[-1][2]["extra"]
    assert extra == {
        "strategy": "direct",
        "decision_source": "decision",
        "has_request": False,
        "external_claim": False,
        "llm_strategy": "recall",
    }
    assert "grounded_candidate" not in extra


async def test_decision_direct_branch_old_questions_zero_predicate_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """decision 旧题面（谓词题缺失 → conservative）→ 策略=decision strategy、零谓词键。"""
    chain = _FakeChain([])
    outcome = _decision_outcome(search_strategy="direct")  # 缺省 utterance_type=None → conservative
    _, emitted = _install_decision(monkeypatch, chain, outcome)

    update = await rewrite(_state(_spec_with_switch(True)), _config())

    assert update["search_strategy"] == "direct"
    assert emitted[-1][2]["extra"] == {
        "strategy": "direct",
        "decision_source": "decision",
    }


async def test_decision_slim_branch_applies_arbitration_and_traces_candidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """decision 瘦身分支出口仲裁：strategy=web + utterance_type=statement_claim
    （派生 !has_request ∧ external_claim）∧ 开关开 → direct（候选降级）+
    grounded_candidate/claim_query 留痕。"""
    chain = _FakeChain([
        {
            "queries": ["苏州 今天 气温 实况"],
            "safety": "none",
            "time_range": None,
            "memory_directive": None,
        }
    ])
    outcome = _decision_outcome(
        search_strategy="web",
        answerable=True,
        utterance_type="statement_claim",
        utterance_type_source="decision",
    )
    model, emitted = _install_decision(monkeypatch, chain, outcome)

    update = await rewrite(_state(_spec_with_switch(True)), _config())

    assert model.schema_seen is RewriteSlimOutput
    assert update["search_strategy"] == "direct"
    assert update["answerable_from_knowledge"] is False  # direct 对齐强制 false
    assert update["rewritten_queries"] == ["苏州 今天 气温 实况"]
    assert emitted[-1][2]["extra"] == {
        "strategy": "direct",
        "decision_source": "decision",
        "has_request": False,
        "external_claim": True,
        "llm_strategy": "web",
        "grounded_candidate": True,
        "claim_query": "苏州 今天 气温 实况",
    }


async def test_decision_slim_switch_off_bypass_keeps_llm_strategy_but_traces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """decision 瘦身分支 + 开关关（shadow）：策略=decision strategy web，谓词与候选留痕照常。"""
    chain = _FakeChain([
        {
            "queries": ["苏州 今天 气温 实况"],
            "safety": "none",
            "time_range": None,
            "memory_directive": None,
        }
    ])
    outcome = _decision_outcome(
        search_strategy="web",
        utterance_type="statement_claim",
        utterance_type_source="decision",
    )
    _, emitted = _install_decision(monkeypatch, chain, outcome)

    update = await rewrite(_state(_spec_with_switch(None)), _config())

    assert update["search_strategy"] == "web"
    extra = emitted[-1][2]["extra"]
    assert extra["grounded_candidate"] is True
    assert extra["claim_query"] == "苏州 今天 气温 实况"
    assert extra["has_request"] is False
    assert extra["external_claim"] is True


async def test_decision_direct_branch_switch_on_has_request_true_keeps_llm_strategy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """decision direct/recall 出口：开关开 ∧ has_request=true → LLM 策略保持
    （防「仲裁开一律 direct」变异——recall 正向免疫）。"""
    chain = _FakeChain([])
    outcome = _decision_outcome(
        search_strategy="recall",
        utterance_type="question",
        utterance_type_source="decision",
    )
    model, emitted = _install_decision(monkeypatch, chain, outcome)

    update = await rewrite(_state(_spec_with_switch(True)), _config())

    assert model.schema_seen is None
    assert update["search_strategy"] == "recall"
    assert emitted[-1][2]["extra"] == {
        "strategy": "recall",
        "decision_source": "decision",
        "has_request": True,
        "external_claim": False,
    }


@pytest.mark.parametrize("strategy", ["verify", "web"])
async def test_decision_slim_branch_switch_on_has_request_true_keeps_llm_strategy(
    monkeypatch: pytest.MonkeyPatch, strategy: str
) -> None:
    """decision 瘦身出口：开关开 ∧ has_request=true → LLM 策略保持（verify/web 正向
    免疫——防「仲裁开一律 direct」变异）。"""
    chain = _FakeChain([
        {
            "queries": ["pgvector Milvus 选型对比"],
            "safety": "none",
            "time_range": None,
            "memory_directive": None,
        }
    ])
    outcome = _decision_outcome(
        search_strategy=strategy,
        query_type="factoid",
        utterance_type="question",
        utterance_type_source="decision",
    )
    model, emitted = _install_decision(monkeypatch, chain, outcome)

    update = await rewrite(_state(_spec_with_switch(True)), _config())

    assert model.schema_seen is RewriteSlimOutput
    assert update["search_strategy"] == strategy
    assert emitted[-1][2]["extra"] == {
        "strategy": strategy,
        "decision_source": "decision",
        "has_request": True,
        "external_claim": False,
    }


async def test_decision_direct_branch_candidate_without_claim_query_zero_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """decision direct 分支：!has_request ∧ external_claim=true ∧ rewritten_queries=[]
    → 核查 query 不可得 → 零候选键（锁 api.md I3「且核查 query 可得」条件）。"""
    chain = _FakeChain([])
    outcome = _decision_outcome(
        search_strategy="direct",
        utterance_type="statement_claim",
        utterance_type_source="decision",
    )
    _, emitted = _install_decision(monkeypatch, chain, outcome)

    update = await rewrite(_state(_spec_with_switch(True)), _config())

    assert update["rewritten_queries"] == []
    extra = emitted[-1][2]["extra"]
    assert extra == {
        "strategy": "direct",
        "decision_source": "decision",
        "has_request": False,
        "external_claim": True,
    }
    assert "grounded_candidate" not in extra
    assert "claim_query" not in extra
