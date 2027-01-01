"""unit 层：travel_intake 真件（travel 批次 2 第二段——单 AI 节点五步闭环，TDD）。

契约锚点：
- nacos-config.md §1 v1.77 `travel.intake.parse`（:86/:184）：intent 四态
  `new_trip|correction_explicit|correction_ambiguous|non_travel`（non_travel=守门，
  非旅游 query 澄清/建议切模式不进规划管道——PRD A67 末条）+ 20 字段 + 逐字段
  confidence（L1）+ missing_fields/assumptions；占位符集批次 2 随实现批定义并写
  单测锁死（本批契约钉字义务）；三源同步（内置 txt ≡ defaults ≡ nacos_init）。
- nacos-config.md §3 `spec.travel.intake.rules`（:582）：L0 确定性抽取四组件
  （regexes/date_rules/city_lexicon/synonyms）先行、零成本零幻觉，只有 L0 不确定
  字段才进 L1；confidence_floor=0.70（L2 灰区一律视为缺项，反编造铁律同构）。
- PRD A66（intake 真件归批次 2；挂起门归批次 5——批次 2 直通形态=缺项仅产出
  missing_fields 快照不挂起不问询）；A73（intake GENERATION 投影归批次 2：metadata
  根键 `mode=travel` + `intake_brief_compact`——镜像 _with_strategy_metadata 先例，
  经 observability.merge_config_metadata 浅拷贝合并；不发 eval_* 键——评估键族
  eval_answer/eval_plan 归 travel_writer/orchestrate 批次 4）。
- 结构化先例=fast_rewrite `build_light_model().with_structured_output(method=
  "function_calling", include_raw=True)` + structured_reasoning.unwrap_structured。
"""

import asyncio
import json
import re
from typing import Any

import pytest

from app.agent.graphs.travel import graph as travel_graph
from app.agent.nodes.travel_intake import (
    DEFAULT_INTAKE_CONFIDENCE_FLOOR,
    DEFAULT_INTAKE_FIELDS,
    DEFAULT_INTAKE_RULES,
    IntakeParseOutput,
    extract_l0,
    resolve_intake_config,
    route_after_intake,
    travel_intake,
)
from app.config_center.defaults import PROMPTS_CONFIG, SPEC_CONFIG
from app.agent.prompts import load_builtin_prompt

_SPEC_DATA_ID = "ai_search.agent.spec.json"

#: L0 全命中 query（六项第一档齐备——免 L1 路径零 LLM 调用的确定性载体）
_FULL_QUERY = "5月1日到5月3日从上海出发去杭州玩3天，2位大人，预算5000元"

_L1_COMPLETE = {
    "intent": "new_trip",
    "fields": {
        "hotel_pref": {"value": "西湖边", "confidence": 0.9},
        "themes": {"value": "自然风光", "confidence": 0.85},
    },
    "missing_fields": [],
    "assumptions": [],
}


class _FakeChain:
    """假结构化 chain：记录调用（prompt/config/计数），返回预置 include_raw 信封。"""

    def __init__(self, result: dict[str, Any]) -> None:
        self._result = result
        self.calls: list[dict[str, Any]] = []

    async def ainvoke(self, prompt: str, config: dict[str, Any] | None = None) -> Any:
        self.calls.append({"prompt": prompt, "config": dict(config or {})})
        return self._result


class _FakeLightModel:
    """假 light 模型：with_structured_output 返回预置假 chain（捕获 schema 形态）。"""

    def __init__(self, result: dict[str, Any]) -> None:
        self._result = result
        self.chains: list[_FakeChain] = []
        self.schemas: list[type] = []

    def with_structured_output(self, schema: type, **_: Any) -> _FakeChain:
        self.schemas.append(schema)
        chain = _FakeChain(self._result)
        self.chains.append(chain)
        return chain


def _base_state(query: str, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "turn_id": "c31b9d74-0000-4000-8000-000000000002",
        "thread_id": "7d2f0a1e-0000-4000-8000-000000000001",
        "user_id": "00000000-0000-4000-8000-000000000001",
        "query": query,
        "mode": "travel",
        "spec": spec if spec is not None else {"travel": {"enabled": True}},
        "query_lang": "zh",
    }


def _travel_spec() -> dict[str, Any]:
    return dict(SPEC_CONFIG["travel"])


def _run_node(state: dict[str, Any], config: dict[str, Any] | None = None) -> dict[str, Any]:
    return asyncio.run(travel_intake(state, config))  # type: ignore[arg-type]


#: 非 real_emit 测试统一 patch 节点内 emit_stage（节点直调无 runnable 上下文，
#: get_stream_writer 会崩）；标 real_emit 的子图 astream 测试用真发射通道。
@pytest.fixture(autouse=True)
def _patch_emit(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    if request.node.get_closest_marker("real_emit"):
        yield
        return
    monkeypatch.setattr(
        "app.agent.nodes.travel_intake.emit_stage", lambda key, status, **_: None
    )
    yield


# ---- ① L0 确定性抽取（零 LLM） ----


class TestL0Extraction:
    def test_regex_rules_hit(self) -> None:
        fields, pending = extract_l0("带2位大人玩3天预算5000元", DEFAULT_INTAKE_RULES)
        assert fields["party_size"]["value"] == "2"
        assert fields["duration_days"]["value"] == "3"
        assert fields["budget"]["value"] == "5000元"  # 单位随值捕获（L0 契约张力裁决）
        assert all(fields[k]["source"] == "l0" for k in ("party_size", "duration_days", "budget"))
        assert "party_size" not in pending and "destination" in pending

    def test_budget_regex_captures_unit_or_bare_number(self) -> None:
        """L0 budget 值带可选单位：1.5万→"1.5万"；5000→"5000"（裸数形态保留）。"""
        wan_fields, _ = extract_l0("去杭州玩预算1.5万", DEFAULT_INTAKE_RULES)
        assert wan_fields["budget"]["value"] == "1.5万"
        bare_fields, _ = extract_l0("去杭州玩预算5000", DEFAULT_INTAKE_RULES)
        assert bare_fields["budget"]["value"] == "5000"

    def test_date_rule_cn_range_hit(self) -> None:
        fields, _ = extract_l0("5月1日到5月3日去杭州", DEFAULT_INTAKE_RULES)
        assert fields["travel_dates"]["value"] == "5月1日到5月3日"

    def test_city_lexicon_hit_destination(self) -> None:
        fields, _ = extract_l0("去杭州玩", DEFAULT_INTAKE_RULES)
        assert fields["destination"]["value"] == "杭州"

    def test_city_lexicon_skips_same_as_origin(self) -> None:
        """防御：origin 正则已命中「上海」时，destination 词典跳过同名词（不误判）。"""
        fields, _ = extract_l0("从上海出发去杭州玩", DEFAULT_INTAKE_RULES)
        assert fields["origin"]["value"] == "上海"
        assert fields["destination"]["value"] == "杭州"

    def test_destination_substring_of_origin_deflected(self) -> None:
        """评审 R2 清偿：origin 带修饰语时 destination 防御子串化——词典词为 origin 值
        子串（「北京」∈「北京的家里」）即跳过该词，出发城市不以 confidence=1.0 误落
        destination；origin 修饰语截断（「北京的家里」→「北京」——「的」为修饰边界，
        值保用户核心词面）。"""
        fields, _ = extract_l0("从北京的家里出发去上海玩3天", DEFAULT_INTAKE_RULES)
        assert fields["origin"]["value"] == "北京"
        assert fields["destination"]["value"] == "上海"

    def test_origin_without_de_modifier_unchanged(self) -> None:
        """无「的」修饰语的 origin 原样保留（截断面零误伤）；目的地与 origin 无词面
        交叠时防御不误伤（destination=北京合法——出发地虹桥机场非北京）。"""
        fields, _ = extract_l0("从虹桥机场出发去北京玩3天", DEFAULT_INTAKE_RULES)
        assert fields["origin"]["value"] == "虹桥机场"
        assert fields["destination"]["value"] == "北京"

    def test_synonyms_hit_maps_normalized_value(self) -> None:
        fields, _ = extract_l0("一家人去青岛玩", DEFAULT_INTAKE_RULES)
        assert fields["companions"]["value"] == "family"

    def test_no_hit_returns_all_pending(self) -> None:
        fields, pending = extract_l0("今天天气怎么样", DEFAULT_INTAKE_RULES)
        assert fields == {}
        assert set(pending) == {f["key"] for f in DEFAULT_INTAKE_FIELDS}

    def test_invalid_rule_entries_tolerated(self) -> None:
        """坏规则条目（缺分隔符/坏正则）跳过不崩——热更面防御。"""
        rules = {
            "regexes": ["bad_entry_without_sep", "party_size::(?P<v>Broken["],
            "date_rules": ["travel_dates::unknown_rule"],
            "city_lexicon": ["malformed"],
            "synonyms": ["a::b::c::d"],
        }
        fields, _pending = extract_l0("任意输入", rules)
        assert fields == {}

    def test_registry_mirror_defaults_seed(self) -> None:
        """代码内置注册表/规则种子 ≡ defaults SPEC_CONFIG travel.intake（双源锁）。"""
        intake_seed = SPEC_CONFIG["travel"]["intake"]
        assert [f["key"] for f in DEFAULT_INTAKE_FIELDS] == [
            f["key"] for f in intake_seed["fields"]
        ]
        assert [f["tier"] for f in DEFAULT_INTAKE_FIELDS] == [
            f["tier"] for f in intake_seed["fields"]
        ]
        assert DEFAULT_INTAKE_RULES == intake_seed["rules"]
        assert DEFAULT_INTAKE_CONFIDENCE_FLOOR == intake_seed["confidence_floor"]


class TestResolveIntakeConfig:
    def test_reads_spec_snapshot(self) -> None:
        spec = _travel_spec()
        fields, rules, floor = resolve_intake_config({"travel": spec})
        assert floor == 0.70
        assert rules == spec["intake"]["rules"]
        assert len(fields) == 20

    def test_missing_section_falls_back_to_builtin(self) -> None:
        fields, rules, floor = resolve_intake_config({})
        assert fields == DEFAULT_INTAKE_FIELDS
        assert rules == DEFAULT_INTAKE_RULES
        assert floor == DEFAULT_INTAKE_CONFIDENCE_FLOOR


# ---- ② 免 L1 路径（L0 全命中 → 零 LLM 调用） ----


class TestL0ShortCircuit:
    def test_full_l0_hit_skips_llm(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = _FakeLightModel({"raw": None, "parsed": IntakeParseOutput(**_L1_COMPLETE)})
        monkeypatch.setattr("app.agent.nodes.travel_intake.build_light_model", lambda *_: fake)
        update = _run_node(_base_state(_FULL_QUERY))
        assert fake.chains == []  # 零 LLM 调用
        brief = update["travel_brief"]
        assert brief["complete"] is True
        assert brief["intent"] == "new_trip"  # 免 L1 路径 intent 缺省（已知简化，见注）
        assert brief["fields"]["destination"]["value"] == "杭州"
        assert brief["missing_fields"] == []

    def test_l0_short_circuit_emits_intake_done(self, monkeypatch: pytest.MonkeyPatch) -> None:
        emitted: list[dict[str, Any]] = []
        monkeypatch.setattr(
            "app.agent.nodes.travel_intake.emit_stage",
            lambda key, status, **_: emitted.append({"stage_key": key, "status": status}),
        )
        _run_node(_base_state(_FULL_QUERY))
        assert emitted == [{"stage_key": "intake", "status": "done"}]

    def test_brief_fields_contract_shape_no_internal_keys(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """brief.fields 契约形状根修（评审 P1-A——data-model §1.24 条目 {value,source}
        两键同形）：L0 命中 source=extracted（内部 l0 不落）、L1 补面 source=extracted
        （内部 l1 不落）、confidence 内部键全链剥离——turn_intakes.brief 列 /
        intake_requested 帧 / 复检 state 单一事实源从落库根上零内部形态。"""
        l1 = {
            "intent": "new_trip",
            "fields": {
                "hotel_pref": {"value": "西湖边", "confidence": 0.9},
            },
            "missing_fields": [],
            "assumptions": [],
        }
        fake = _FakeLightModel({"raw": None, "parsed": IntakeParseOutput(**l1)})
        monkeypatch.setattr("app.agent.nodes.travel_intake.build_light_model", lambda *_: fake)
        update = _run_node(_base_state("从上海出发去杭州玩，酒店想住西湖边"))
        fields = update["travel_brief"]["fields"]
        # L0 命中键：extracted + 无 confidence
        assert fields["destination"] == {"value": "杭州", "source": "extracted"}
        assert fields["origin"] == {"value": "上海", "source": "extracted"}
        # L1 补面键：extracted + 无 confidence（内部 l1/confidence 不出 brief）
        assert fields["hotel_pref"] == {"value": "西湖边", "source": "extracted"}
        for _key, entry in fields.items():
            assert set(entry) == {"value", "source"}, f"条目键集违约：{entry}"
            assert entry["source"] in ("extracted", "user", "assist")


class TestL0TimeoutGuard:
    def test_l0_extract_timeout_falls_back_to_full_pending(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """评审 P2 清偿②：extract_l0 经 to_thread+wait_for 超时包络——运营热更正则
        灾难回溯（ReDoS）冻结事件循环的运行面防线（validator 静态拒收为第一道发布口
        拦截）。超时 → errors[] 留痕 {"stage":"intake","reason":"intake_l0_timeout"}
        （诊断码非封闭枚举沿 intake_parse_failed 先例）+ L0 空、注册表全 pending 进
        L1 兜底（不崩、不置 degraded、直通形态不终止）。"""
        import time as _time

        monkeypatch.setattr("app.agent.nodes.travel_intake._L0_EXTRACT_TIMEOUT_S", 0.01)

        def _slow_extract(*_args: Any, **_kwargs: Any) -> tuple[dict, list]:
            _time.sleep(0.2)
            return {}, []

        monkeypatch.setattr("app.agent.nodes.travel_intake.extract_l0", _slow_extract)
        fake = _FakeLightModel({"raw": None, "parsed": IntakeParseOutput(**_L1_COMPLETE)})
        monkeypatch.setattr("app.agent.nodes.travel_intake.build_light_model", lambda *_: fake)

        update = _run_node(_base_state(_FULL_QUERY))

        assert {"stage": "intake", "reason": "intake_l0_timeout"} in (update.get("errors") or [])
        brief = update["travel_brief"]
        assert brief["l0_only"] is False  # 超时回落=全 pending 进 L1 兜底


# ---- ③ L1 结构化解析（mock）+ L2 缺项判定 ----


class TestL1Parse:
    def test_l1_merges_with_l0_priority(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """L1 只补 pending 字段；对 L0 已命中字段不覆盖（L0 确定性优先）。"""
        l1 = {
            "intent": "new_trip",
            "fields": {
                "destination": {"value": "苏州", "confidence": 0.9},  # 试图覆盖 L0 命中
                "hotel_pref": {"value": "西湖边", "confidence": 0.9},
            },
            "missing_fields": [],
            "assumptions": [],
        }
        fake = _FakeLightModel({"raw": None, "parsed": IntakeParseOutput(**l1)})
        monkeypatch.setattr("app.agent.nodes.travel_intake.build_light_model", lambda *_: fake)
        state = _base_state("从上海出发去杭州玩，酒店想住西湖边")
        update = _run_node(state)
        assert fake.chains and fake.chains[0].calls  # 有 pending → 调了 L1
        brief = update["travel_brief"]
        assert brief["fields"]["destination"]["value"] == "杭州"  # L0 优先不被覆盖
        assert brief["fields"]["hotel_pref"]["value"] == "西湖边"

    def test_l2_low_confidence_goes_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """L2：L1 置信 < confidence_floor=0.70 的字段一律视为缺项（代码侧权威重算，
        不采信 L1 自报 missing_fields——防双源漂移）。"""
        l1 = {
            "intent": "new_trip",
            "fields": {
                "budget": {"value": "大概不少钱", "confidence": 0.4},  # 低于 floor
                "hotel_pref": {"value": "湖景", "confidence": 0.95},
            },
            "missing_fields": [],  # L1 自报为空——代码侧仍判缺
            "assumptions": [],
        }
        fake = _FakeLightModel({"raw": None, "parsed": IntakeParseOutput(**l1)})
        monkeypatch.setattr("app.agent.nodes.travel_intake.build_light_model", lambda *_: fake)
        update = _run_node(_base_state("从上海出发去杭州玩3天2位预算说不清"))
        brief = update["travel_brief"]
        assert brief["missing_fields"]  # 非空
        assert "budget" in brief["missing_fields"]
        assert "budget" not in brief["fields"]  # 低置信字段不进 brief.fields
        assert "hotel_pref" in brief["fields"]

    def test_tier1_missing_marks_incomplete_but_still_passthrough(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """批次 2 直通形态：第一档缺项 → complete=False 但不挂起不问询（挂起门归
        批次 5），轮照常下传 orchestrate——missing_fields 仅快照供单测断言。"""
        l1 = {
            "intent": "new_trip",
            "fields": {"destination": {"value": "杭州", "confidence": 0.95}},
            "missing_fields": [],
            "assumptions": [],
        }
        fake = _FakeLightModel({"raw": None, "parsed": IntakeParseOutput(**l1)})
        monkeypatch.setattr("app.agent.nodes.travel_intake.build_light_model", lambda *_: fake)
        update = _run_node(_base_state("去杭州玩"))
        brief = update["travel_brief"]
        assert brief["complete"] is False
        assert "origin" in brief["missing_fields"]
        assert "travel_dates" in brief["missing_fields"]
        assert "intake_requested" not in json.dumps(update)  # 零挂起帧形态

    def test_llm_failure_falls_back_to_l0(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """传输/解析失败 → 回落 L0 结果 + errors[] 留痕（intake_parse_failed 诊断码，
        非封闭枚举沿 vision_failed 先例），不终止直通形态。"""
        from langchain_core.exceptions import OutputParserException

        class _BoomChain:
            async def ainvoke(self, prompt: str, config: Any = None) -> Any:
                raise OutputParserException("bad structure")

        class _BoomModel:
            def with_structured_output(self, schema: type, **_: Any) -> _BoomChain:
                return _BoomChain()

        monkeypatch.setattr("app.agent.nodes.travel_intake.build_light_model", lambda *_: _BoomModel())
        update = _run_node(_base_state("去杭州玩"))
        brief = update["travel_brief"]
        assert brief["fields"]["destination"]["value"] == "杭州"  # L0 结果保留
        assert brief["intent"] == "new_trip"
        assert update["errors"] == [{"stage": "intake", "reason": "intake_parse_failed"}]


# ---- ④ non_travel 守门（不进规划管道——PRD A67 末条） ----


class TestNonTravelGuard:
    def test_route_sends_non_travel_to_end(self) -> None:
        from langgraph.graph import END

        assert route_after_intake({"travel_brief": {"intent": "non_travel"}}) == END
        assert route_after_intake({"travel_brief": {"intent": "new_trip"}}) == "travel_orchestrate"

    def test_non_travel_produces_guard_reply_and_skips_planning(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        l1 = {
            "intent": "non_travel",
            "fields": {},
            "missing_fields": [],
            "assumptions": [],
        }
        fake = _FakeLightModel({"raw": None, "parsed": IntakeParseOutput(**l1)})
        monkeypatch.setattr("app.agent.nodes.travel_intake.build_light_model", lambda *_: fake)
        update = _run_node(_base_state("帮我写一段周报"))
        assert "旅游" in update["answer_md"]  # 守门文案（澄清/建议切模式）
        assert update["travel_brief"]["intent"] == "non_travel"

    @pytest.mark.real_emit
    def test_non_travel_subgraph_sequence_stops_after_intake(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """子图级锁：non_travel 轮事件序列止于 stage(intake,done)——orchestrate/
        conflict/write 全不出现（不进规划管道的结构性证明）。"""
        l1 = {"intent": "non_travel", "fields": {}, "missing_fields": [], "assumptions": []}
        fake = _FakeLightModel({"raw": None, "parsed": IntakeParseOutput(**l1)})
        monkeypatch.setattr("app.agent.nodes.travel_intake.build_light_model", lambda *_: fake)

        async def _run() -> list[dict[str, Any]]:
            events: list[dict[str, Any]] = []
            async for chunk in travel_graph.astream(_base_state("帮我写一段周报"), stream_mode="custom"):
                events.append(chunk)
            return events

        events = asyncio.run(_run())
        keys = {(str(e.get("stage_key")), str(e.get("status"))) for e in events}
        assert keys == {("intake", "done")}
        assert all(e.get("stage_key") != "orchestrate" for e in events)


# ---- ⑤ GENERATION metadata 投影（A73——intake 归批次 2） ----


class TestGenerationMetadata:
    def test_metadata_mode_travel_and_brief_compact(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = _FakeLightModel({"raw": None, "parsed": IntakeParseOutput(**_L1_COMPLETE)})
        monkeypatch.setattr("app.agent.nodes.travel_intake.build_light_model", lambda *_: fake)
        asyncio.run(
            travel_intake(
                _base_state("从上海出发去杭州玩，酒店想住西湖边"),
                {"metadata": {"keep": 1}},
            )
        )
        assert fake.chains, "有 pending 字段时应走 L1"
        call_config = fake.chains[-1].calls[0]["config"]
        metadata = call_config.get("metadata") or {}
        assert metadata.get("mode") == "travel"
        assert metadata.get("keep") == 1  # 既有 metadata 键保留（浅拷贝合并先例）
        compact = metadata.get("intake_brief_compact")
        assert isinstance(compact, str) and json.loads(compact)  # JSON 可解析

    def test_metadata_absent_config_safe(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = _FakeLightModel({"raw": None, "parsed": IntakeParseOutput(**_L1_COMPLETE)})
        monkeypatch.setattr("app.agent.nodes.travel_intake.build_light_model", lambda *_: fake)
        update = _run_node(_base_state("从上海出发去杭州玩，酒店想住西湖边"), config=None)
        assert update["travel_brief"]["fields"]["destination"]["value"] == "杭州"


# ---- ⑥ 占位符集锁死 + 三源同步（契约 :184 本批钉字义务） ----


class TestPlaceholderContract:
    PLACEHOLDER_RE = re.compile(r"{{(\w+)}}")

    def test_placeholder_set_locked(self) -> None:
        """travel.intake.parse 模板占位符集合锁死（契约 §1 v1.77「批次 2 随实现批
        定义并写单测锁死」）。"""
        expected = {"query", "fields_registry", "l0_extracted", "pending_fields", "confidence_floor"}
        template = PROMPTS_CONFIG["prompts"]["travel.intake.parse"]
        assert set(self.PLACEHOLDER_RE.findall(template)) == expected

    def test_triple_source_parity(self) -> None:
        """三源同步：内置 txt ≡ defaults PROMPTS_CONFIG（nacos_init 侧由
        TestNacosInitScriptParity 全量 equality 兜底，此处直读脚本再钉一层）。"""
        assert load_builtin_prompt("travel.intake.parse") == PROMPTS_CONFIG["prompts"]["travel.intake.parse"]

    def test_render_uses_registry_and_floor(self) -> None:
        """渲染管道：fields_registry 渲染 20 项注册表、confidence_floor 渲染快照值、
        pending_fields 渲染 L0 未命中清单、渲染结果零残留占位符。"""
        from app.agent.nodes.travel_intake import render_intake_prompt

        spec = _travel_spec()
        fields, rules, floor = resolve_intake_config({"travel": spec})
        hits, pending = extract_l0("从上海出发去杭州玩，酒店想住西湖边", rules)
        text = render_intake_prompt(
            query="从上海出发去杭州玩，酒店想住西湖边",
            l0_fields=hits,
            pending_fields=pending,
            fields_registry=fields,
            floor=floor,
        )
        assert "origin" in text and "trip_shape" in text  # 注册表全量渲染
        assert "0.7" in text  # floor 渲染
        assert "{{" not in text  # 零残留占位符（fail-fast 管道零残留）
        assert "destination" in text  # pending 渲染含 L0 未命中键


# ---- ⑦ 直通形态子图序列（真件替换桩后 G3 面——第一段序列测试同型） ----


@pytest.mark.real_emit
class TestPassthroughSequence:
    @pytest.mark.real_emit
    def test_full_sequence_with_mocked_l1(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = _FakeLightModel({"raw": None, "parsed": IntakeParseOutput(**_L1_COMPLETE)})
        monkeypatch.setattr("app.agent.nodes.travel_intake.build_light_model", lambda *_: fake)

        async def _run() -> list[dict[str, Any]]:
            events: list[dict[str, Any]] = []
            async for chunk in travel_graph.astream(
                _base_state("从上海出发去杭州玩，酒店想住西湖边"), stream_mode="custom"
            ):
                events.append(chunk)
            return events

        events = asyncio.run(_run())
        assert [(str(e.get("stage_key")), str(e.get("status"))) for e in events][:2] == [
            ("intake", "done"),
            ("orchestrate", "running"),
        ]
        assert any(e.get("stage_key") == "write" and e.get("status") == "done" for e in events)
