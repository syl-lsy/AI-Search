"""unit 层：travel 专家 middleware 六件装配 + 观测投影面（travel 批次 4——钉定书
`docs/research/travel-b4-interface-sheet-20261231.md` §三.3/§七落地；REQ-079/M8/ADR-026）。

契约锚点：
- §3.3 装配顺序六件（官方三件→自研三件；先 resilience、再请求整形、后观测——
  观测置于 PII 之后保证 metadata 零 PII）：ModelRetry → ModelFallback（链非空才装）
  → ModelCallLimit(exit_behavior="error") → DynamicPrompt → PiiShell → Observation；
- §7.1 GENERATION metadata 投影键面：`mode="travel"` 根键 + `tools_summary_compact`
  （JSON 串 `[{"tool","args"(≤120 截断),"status":"ok|empty|error|budget"}]`，≤40 条；
  数组值豁免 200——sources_compact 先例）+ `trip_plan_compact`（≤200 标量风格 JSON）
  + `intake_brief_compact`（复用 travel_intake._brief_compact 同源形态——零重复实现）；
  空值省略键（可省不置 null，沿 v1.12 images 先例）；
- §十.4 PII 次序铁律：PiiShell（#5）先于 Observation（#6）——先 mask 后 record，
  metadata 零 PII（单测断言次序）；
- §十.1 本地常量回落（禁 import config_center 直读 SPEC_CONFIG——DEFAULT_* 先例）：
  spec 缺键回落 expert 五键提案值（model_retry_max=2/max_model_calls=25/pii mask）。
"""

import json
from typing import Any

import pytest
from langchain.agents.middleware import (
    ModelCallLimitMiddleware,
    ModelFallbackMiddleware,
    ModelRetryMiddleware,
)
from langchain_core.messages import SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.prebuilt.tool_node import ToolCallRequest

from app.agent.tools.travel.guards import BUDGET_EXHAUSTED_NOTE
from app.agent.travel_middleware import (
    DEFAULT_EXPERT_MAX_MODEL_CALLS,
    DEFAULT_EXPERT_MODEL_RETRY_MAX,
    TOOL_RECORDER_CONFIG_KEY,
    TOOLS_SUMMARY_ARG_MAX_CHARS,
    TOOLS_SUMMARY_MAX_ENTRIES,
    TRIP_PLAN_COMPACT_MAX_CHARS,
    DynamicPromptMiddleware,
    PiiShellMiddleware,
    ToolCallRecorder,
    TravelObservationMiddleware,
    assemble_expert_middleware,
    travel_writer_metadata,
    trip_plan_compact,
    with_travel_writer_metadata,
)
from app.agent.prompts import PromptRenderError

# ── 假体 ──


def _request(args: dict[str, Any], name: str = "web_search") -> ToolCallRequest:
    return ToolCallRequest(
        tool_call={"name": name, "args": args, "id": "call_1", "type": "tool_call"},
        tool=None,
        state={},
        runtime=None,  # type: ignore[arg-type] —— 图外直调形态（文档明示 optional None）
    )


def _request_raw_args(args: Any, name: str = "web_search") -> ToolCallRequest:
    """args 任意形态请求（F3：legacy ToolCall args 可为 JSON str——形态保真探针）。"""
    return ToolCallRequest(
        tool_call={"name": name, "args": args, "id": "call_1", "type": "tool_call"},
        tool=None,
        state={},
        runtime=None,  # type: ignore[arg-type]
    )


class _FakeConfigRuntime:
    """ToolRuntime 假体（仅 config 面——observation configurable 注入缝消费）。"""

    def __init__(self, configurable: dict[str, Any]) -> None:
        self.config = {"configurable": configurable}


class _FakeModel:
    """模型实例假体（ModelFallbackMiddleware 只接受实例/别名串二态——字符串会触发
    init_chat_model 推断，测试用实例假体隔离装配面）。"""

    def __init__(self, alias: str) -> None:
        self.alias = alias


def _request_with_runtime(configurable: dict[str, Any]) -> ToolCallRequest:
    return ToolCallRequest(
        tool_call={"name": "fliggy_search", "args": {"query": "杭州机票"}, "id": "call_2", "type": "tool_call"},
        tool=None,
        state={},
        runtime=_FakeConfigRuntime(configurable),  # type: ignore[arg-type]
    )


# ── ① ToolCallRecorder + tools_summary_compact（键面/截断/封顶）──


class TestToolCallRecorder:
    def test_summary_key_surface(self) -> None:
        """条目形状恰三键 {tool,args,status}；JSON 串可回读；status 四值域保真。"""
        recorder = ToolCallRecorder()
        recorder.record("fliggy_search", '{"query":"杭州"}', "ok")
        recorder.record("web_search", '{"query":"天气"}', "empty")
        recorder.record("amap_route", '{"from":"a"}', "error")
        recorder.record("travel_weather", '{"city":"杭州"}', "budget")
        summary = recorder.tools_summary_compact()
        assert summary is not None
        entries = json.loads(summary)
        assert entries == [
            {"tool": "fliggy_search", "args": '{"query":"杭州"}', "status": "ok"},
            {"tool": "web_search", "args": '{"query":"天气"}', "status": "empty"},
            {"tool": "amap_route", "args": '{"from":"a"}', "status": "error"},
            {"tool": "travel_weather", "args": '{"city":"杭州"}', "status": "budget"},
        ]

    def test_empty_recorder_returns_none(self) -> None:
        """零调用 → None（键可省不置 null——调用方省键，不伪造空数组/空串）。"""
        assert ToolCallRecorder().tools_summary_compact() is None

    def test_entries_capped_at_40(self) -> None:
        """≤40 条封顶（tool_limits 有界面；超出截断保留先记录的前 40 条）。"""
        recorder = ToolCallRecorder()
        for index in range(TOOLS_SUMMARY_MAX_ENTRIES + 5):
            recorder.record("web_search", str(index), "ok")
        summary = recorder.tools_summary_compact()
        assert summary is not None
        entries = json.loads(summary)
        assert len(entries) == TOOLS_SUMMARY_MAX_ENTRIES
        assert entries[0]["args"] == "0"
        assert entries[-1]["args"] == str(TOOLS_SUMMARY_MAX_ENTRIES - 1)

    def test_args_truncated_at_120(self) -> None:
        """args >120 字符 → 截断 ≤120（纯切片，零省略号——确定性口径）。"""
        recorder = ToolCallRecorder()
        long_args = json.dumps({"query": "长" * 200}, ensure_ascii=False)
        assert len(long_args) > TOOLS_SUMMARY_ARG_MAX_CHARS
        recorder.record("web_search", long_args, "ok")
        summary = recorder.tools_summary_compact()
        assert summary is not None
        entry = json.loads(summary)[0]
        assert len(entry["args"]) == TOOLS_SUMMARY_ARG_MAX_CHARS

    def test_array_value_exempt_from_200(self) -> None:
        """tools_summary_compact 数组值豁免 200（sources_compact 先例——多条
        args=120 使整串 >200，仍完整透出不二次截断）。"""
        recorder = ToolCallRecorder()
        recorder.record("web_search", "x" * TOOLS_SUMMARY_ARG_MAX_CHARS, "ok")
        recorder.record("fliggy_search", "y" * TOOLS_SUMMARY_ARG_MAX_CHARS, "ok")
        summary = recorder.tools_summary_compact()
        assert summary is not None
        assert len(summary) > 200
        assert len(json.loads(summary)) == 2

    def test_args_url_query_secret_masked(self) -> None:
        """F4：args 里 URL query 密钥盲区（?key=/?token=）经 redact_secret_query 掩码
        ——非密钥参数保真、密钥值零落 metadata。"""
        recorder = ToolCallRecorder()
        recorder.record(
            "url_reader", "https://mcp.example/sse?key=SECRETKEY123&token=TOK987&city=杭州", "ok"
        )
        summary = recorder.tools_summary_compact()
        assert summary is not None
        args_text = json.loads(summary)[0]["args"]
        assert "SECRETKEY123" not in args_text
        assert "TOK987" not in args_text
        assert "key=***" in args_text and "token=***" in args_text
        assert "city=杭州" in args_text

    def test_secret_masked_before_truncation(self) -> None:
        """F4 次序铁律：先 redact_secret_query 后截断——超长密钥值不因截断残留前缀。"""
        recorder = ToolCallRecorder()
        long_secret = "A" * 200
        recorder.record("url_reader", f"https://h.example/p?key={long_secret}", "ok")
        summary = recorder.tools_summary_compact()
        assert summary is not None
        args_text = json.loads(summary)[0]["args"]
        assert args_text == "https://h.example/p?key=***"
        assert "AAAA" not in args_text


# ── ② trip_plan_compact（≤200 标量风格）──


def _plan_payload(alias: bool) -> dict[str, Any]:
    """TripPlan 投影消费面两形态（camel artifact by_alias / snake model_dump）。"""
    budget = {
        "categories": [
            {"category": "transport", "amount": 1200.0},
            {"category": "hotel", "amount": 800.0},
        ],
        "overage_percent": 0.2,
    }
    if alias:
        budget["overagePercent"] = budget.pop("overage_percent")
    return {
        "title": "杭州三日亲子游",
        "start_date": "2027-05-01",
        "end_date": "2027-05-03",
        "destination": {"name": "杭州", "bbox": {}},
        "days": [{"date": "2027-05-01"}, {"date": "2027-05-02"}, {"date": "2027-05-03"}],
        "budget": budget,
    }


class TestTripPlanCompact:
    def test_scalar_keys_within_200(self) -> None:
        """键面恰六标量键；≤200；days=天数、budget_total=分类金额和、destination=name。"""
        text = trip_plan_compact(_plan_payload(alias=False), conflict_count=2)
        assert text is not None
        assert len(text) <= TRIP_PLAN_COMPACT_MAX_CHARS
        payload = json.loads(text)
        assert set(payload) == {"title", "days", "destination", "budget_total", "overage_percent", "conflict_count"}
        assert payload == {
            "title": "杭州三日亲子游",
            "days": 3,
            "destination": "杭州",
            "budget_total": 2000,
            "overage_percent": 0.2,
            "conflict_count": 2,
        }

    def test_camel_artifact_form_accepted(self) -> None:
        """artifact（camelCase by_alias）形态同面可投影——overagePercent 同值。"""
        text = trip_plan_compact(_plan_payload(alias=True), conflict_count=0)
        assert text is not None
        payload = json.loads(text)
        assert payload["overage_percent"] == 0.2
        assert payload["budget_total"] == 2000

    def test_long_title_truncated_to_fit_200(self) -> None:
        """超长 title → 渐进截断保证整串 ≤200（确定性收缩；其余标量保真）。"""
        plan = _plan_payload(alias=False)
        plan["title"] = "长" * 500
        text = trip_plan_compact(plan, conflict_count=0)
        assert text is not None
        assert len(text) <= TRIP_PLAN_COMPACT_MAX_CHARS
        payload = json.loads(text)
        assert payload["days"] == 3
        assert payload["budget_total"] == 2000

    def test_invalid_plan_returns_none(self) -> None:
        """plan 缺席/非 Mapping/空 → None（键省略，不置 null 不伪造）。"""
        assert trip_plan_compact(None) is None
        assert trip_plan_compact({}) is None
        assert trip_plan_compact("not-a-mapping") is None  # type: ignore[arg-type]

    def test_conflict_count_defaults_zero(self) -> None:
        """conflict_count 缺省 0（无冲突清单=零冲突，不缺键）。"""
        text = trip_plan_compact(_plan_payload(alias=False))
        assert text is not None
        assert json.loads(text)["conflict_count"] == 0


# ── ③ travel_writer_metadata / with_travel_writer_metadata（_with_strategy_metadata 先例镜像）──


class TestTravelWriterMetadata:
    def test_four_keys_present(self) -> None:
        """全供给 → 恰四键：mode 根键 + 三 compact；形态全部字符串标量。"""
        recorder = ToolCallRecorder()
        recorder.record("web_search", '{"query":"q"}', "ok")
        metadata = travel_writer_metadata(
            {"mode": "travel"},
            recorder=recorder,
            plan=_plan_payload(alias=False),
            conflict_count=1,
            brief={"fields": {"destination": {"value": "杭州", "confidence": 1.0}}, "missing_fields": []},
        )
        assert metadata["mode"] == "travel"
        assert isinstance(metadata["tools_summary_compact"], str)
        assert isinstance(metadata["trip_plan_compact"], str)
        assert isinstance(metadata["intake_brief_compact"], str)
        assert json.loads(metadata["intake_brief_compact"]) == {
            "l0": ["destination"],
            "pending": 0,
        }

    def test_empty_values_omit_keys(self) -> None:
        """空供给 → 仅 mode 根键；可省键一律缺席（不置 null——v1.12 images 先例）。"""
        metadata = travel_writer_metadata({"mode": "travel"})
        assert metadata == {"mode": "travel"}

    def test_partial_supply_omits_only_empty_keys(self) -> None:
        """部分供给：recorder 空→tools_summary 缺席；plan 在→trip_plan 在场。"""
        metadata = travel_writer_metadata(
            {"mode": "travel"},
            recorder=ToolCallRecorder(),
            plan=_plan_payload(alias=False),
        )
        assert "tools_summary_compact" not in metadata
        assert "intake_brief_compact" not in metadata
        assert "trip_plan_compact" in metadata

    def test_malformed_brief_omits_key(self) -> None:
        """brief 非 Mapping → intake_brief_compact 缺席（投影零崩）。"""
        metadata = travel_writer_metadata(
            {"mode": "travel"}, brief="not-a-mapping"  # type: ignore[arg-type]
        )
        assert "intake_brief_compact" not in metadata
        assert metadata["mode"] == "travel"

    def test_with_travel_writer_metadata_merges_config(self) -> None:
        """config 浅拷贝合并（callbacks/configurable 原对象保留、既有 metadata 键保留、
        原 config 不被原地改——merge_config_metadata 先例语义）。"""
        callbacks: list[Any] = [object()]
        configurable: dict[str, Any] = {"usage_collector": object()}
        config: RunnableConfig = {
            "callbacks": callbacks,
            "configurable": configurable,
            "metadata": {"turn_id": "t1", "langgraph_node": "travel_writer"},
        }
        original_metadata = dict(config["metadata"] or {})
        merged = with_travel_writer_metadata(
            config, {"mode": "travel"}, plan=_plan_payload(alias=False)
        )
        merged_metadata: dict[str, Any] = dict(merged.get("metadata") or {})
        # 新 config（浅拷贝面）：callbacks/configurable 原对象原样保留
        assert merged.get("callbacks") is callbacks
        assert merged.get("configurable") is configurable
        assert merged_metadata["turn_id"] == "t1"
        assert merged_metadata["langgraph_node"] == "travel_writer"
        assert merged_metadata["mode"] == "travel"
        assert "trip_plan_compact" in merged_metadata
        # 原 config 零污染
        assert original_metadata == {"turn_id": "t1", "langgraph_node": "travel_writer"}
        assert config["metadata"] == original_metadata


# ── ④ TravelObservationMiddleware（status 四态分类）──


class TestTravelObservationMiddleware:
    async def _run(self, middleware: TravelObservationMiddleware, request: ToolCallRequest, handler: Any) -> Any:
        return await middleware.awrap_tool_call(request, handler)

    async def test_ok_status(self) -> None:
        recorder = ToolCallRecorder()
        middleware = TravelObservationMiddleware(recorder)

        async def handler(_request: ToolCallRequest) -> ToolMessage:
            return ToolMessage(content="航班结果", tool_call_id="call_1")

        await self._run(middleware, _request({"query": "杭州机票"}), handler)
        assert recorder.tools_summary_compact() == json.dumps(
            [{"tool": "web_search", "args": '{"query":"杭州机票"}', "status": "ok"}],
            ensure_ascii=False, separators=(",", ":"),
        )

    async def test_empty_status(self) -> None:
        recorder = ToolCallRecorder()
        middleware = TravelObservationMiddleware(recorder)

        async def handler(_request: ToolCallRequest) -> ToolMessage:
            return ToolMessage(content="", tool_call_id="call_1")

        await self._run(middleware, _request({"query": "冷门"}), handler)
        entries = json.loads(recorder.tools_summary_compact() or "[]")
        assert entries[0]["status"] == "empty"

    async def test_budget_status(self) -> None:
        """固定引导注内容 → budget 态（超限拒绝经 ToolMessage 终态注回流——guards
        wrapper 与 interceptor 两路径同形态）。"""
        recorder = ToolCallRecorder()
        middleware = TravelObservationMiddleware(recorder)

        async def handler(_request: ToolCallRequest) -> ToolMessage:
            return ToolMessage(content=BUDGET_EXHAUSTED_NOTE, tool_call_id="call_1")

        await self._run(middleware, _request({"query": "q"}), handler)
        entries = json.loads(recorder.tools_summary_compact() or "[]")
        assert entries[0]["status"] == "budget"
        # 预算注不进 args 投影（args 只记入参）
        assert entries[0]["args"] == '{"query":"q"}'

    async def test_error_status_reraises(self) -> None:
        """handler 异常 → error 记录 + 原异常上抛（不吞错——护栏族语义）。"""
        recorder = ToolCallRecorder()
        middleware = TravelObservationMiddleware(recorder)

        async def handler(_request: ToolCallRequest) -> ToolMessage:
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            await self._run(middleware, _request({"query": "q"}), handler)
        entries = json.loads(recorder.tools_summary_compact() or "[]")
        assert entries[0]["status"] == "error"

    async def test_none_recorder_reads_configurable(self) -> None:
        """recorder=None → configurable 注入缝读取（TOOL_RECORDER_CONFIG_KEY；
        TurnRunner 注入面同缝）。"""
        shared = ToolCallRecorder()
        middleware = TravelObservationMiddleware(None)
        request = _request_with_runtime({TOOL_RECORDER_CONFIG_KEY: shared})

        async def handler(_request: ToolCallRequest) -> ToolMessage:
            return ToolMessage(content="结果", tool_call_id="call_2")

        await self._run(middleware, request, handler)
        entries = json.loads(shared.tools_summary_compact() or "[]")
        assert entries[0]["tool"] == "fliggy_search"
        assert entries[0]["status"] == "ok"

    async def test_none_recorder_without_runtime_no_crash(self) -> None:
        """recorder=None 且 runtime=None（图外直调）→ 零记录零崩（投影尽力语义）。"""

        async def handler(_request: ToolCallRequest) -> ToolMessage:
            return ToolMessage(content="结果", tool_call_id="call_1")

        await self._run(TravelObservationMiddleware(None), _request({"q": 1}), handler)

    async def test_url_query_secret_masked_in_recorded_args(self) -> None:
        """F4：观测中间件记录带 URL query 密钥的 args → recorder 掩码后落条目。"""
        recorder = ToolCallRecorder()
        middleware = TravelObservationMiddleware(recorder)

        async def handler(_request: ToolCallRequest) -> ToolMessage:
            return ToolMessage(content="结果", tool_call_id="call_1")

        await self._run(
            middleware,
            _request({"url": "https://api.example/sse?token=TOKEN_ABC&q=西湖"}),
            handler,
        )
        entries = json.loads(recorder.tools_summary_compact() or "[]")
        assert "TOKEN_ABC" not in entries[0]["args"]
        assert "token=***" in entries[0]["args"]
        assert "q=西湖" in entries[0]["args"]


# ── ⑤ PiiShellMiddleware（mask 留痕不静默）──


class TestPiiShellMiddleware:
    async def test_masks_args_and_output(self) -> None:
        """入参 PII → handler 收到已脱敏 args；出参 ToolMessage PII → 已脱敏返回。"""
        middleware = PiiShellMiddleware(enabled=True, strategy="mask")
        seen: dict[str, Any] = {}

        async def handler(request: ToolCallRequest) -> ToolMessage:
            seen["args"] = request.tool_call["args"]
            return ToolMessage(content="联系 13800138000 获取详情", tool_call_id="call_1")

        result = await middleware.awrap_tool_call(
            _request({"query": "手机号 13800138000 的行程"}), handler
        )
        assert isinstance(result, ToolMessage)
        assert "13800138000" not in str(result.content)
        assert "[手机号]" in str(result.content)
        assert "13800138000" not in json.dumps(seen["args"], ensure_ascii=False)

    async def test_no_pii_passthrough_untouched(self) -> None:
        """零 PII：args 与 ToolMessage 原对象透传（零拷贝路径——请求不被 override）。"""
        middleware = PiiShellMiddleware(enabled=True, strategy="mask")
        request = _request({"query": "杭州天气"})

        async def handler(r: ToolCallRequest) -> ToolMessage:
            assert r is request  # 零 PII 时不重建 request
            return ToolMessage(content="晴", tool_call_id="call_1")

        result = await middleware.awrap_tool_call(request, handler)
        assert isinstance(result, ToolMessage)
        assert str(result.content) == "晴"

    async def test_disabled_passthrough(self) -> None:
        """pii_guard_enabled=false → 完全旁路（灰度 kill switch）。"""
        middleware = PiiShellMiddleware(enabled=False, strategy="mask")
        request = _request({"query": "手机号 13800138000"})

        async def handler(r: ToolCallRequest) -> ToolMessage:
            assert r is request  # 未 override
            return ToolMessage(content="13800138000", tool_call_id="call_1")

        result = await middleware.awrap_tool_call(request, handler)
        assert isinstance(result, ToolMessage)
        assert str(result.content) == "13800138000"

    async def test_masks_json_string_args(self) -> None:
        """F3：legacy str 形态 args（JSON 对象串）→ 解析后同掩蔽管线、保持 str 形态
        下传（PII 零出域）。"""
        middleware = PiiShellMiddleware(enabled=True, strategy="mask")
        raw = json.dumps({"query": "联系 13800138000 机主"}, ensure_ascii=False)
        seen: dict[str, Any] = {}

        async def handler(request: ToolCallRequest) -> ToolMessage:
            seen["args"] = request.tool_call["args"]
            return ToolMessage(content="ok", tool_call_id="call_1")

        await middleware.awrap_tool_call(_request_raw_args(raw), handler)
        assert isinstance(seen["args"], str)
        assert "13800138000" not in seen["args"]
        assert "[手机号]" in seen["args"]
        assert json.loads(seen["args"])["query"] == "联系 [手机号] 机主"

    async def test_masks_unparseable_string_args(self) -> None:
        """F3：str 形态 args 非 JSON（解析失败）→ 保守整串掩蔽（不原样外泄）。"""
        middleware = PiiShellMiddleware(enabled=True, strategy="mask")
        raw = "查询手机号 13800138000 的行程"
        seen: dict[str, Any] = {}

        async def handler(request: ToolCallRequest) -> ToolMessage:
            seen["args"] = request.tool_call["args"]
            return ToolMessage(content="ok", tool_call_id="call_1")

        await middleware.awrap_tool_call(_request_raw_args(raw), handler)
        assert isinstance(seen["args"], str)
        assert "13800138000" not in seen["args"]
        assert "[手机号]" in seen["args"]

    async def test_masks_numeric_string_args(self) -> None:
        """P3-f：纯数字 str args（json.loads→int）→ 回落 _mask_text（不绕过掩蔽）。"""
        middleware = PiiShellMiddleware(enabled=True, strategy="mask")
        seen: dict[str, Any] = {}

        async def handler(request: ToolCallRequest) -> ToolMessage:
            seen["args"] = request.tool_call["args"]
            return ToolMessage(content="ok", tool_call_id="call_1")

        await middleware.awrap_tool_call(_request_raw_args("13800138000"), handler)
        assert isinstance(seen["args"], str)
        assert "13800138000" not in seen["args"]
        assert "[手机号]" in seen["args"]

    async def test_plain_string_args_without_pii_untouched(self) -> None:
        """F3：str 形态 args 无 PII → 原请求透传（零拷贝路径不变）。"""
        middleware = PiiShellMiddleware(enabled=True, strategy="mask")
        request = _request_raw_args('{"query":"杭州天气"}')

        async def handler(r: ToolCallRequest) -> ToolMessage:
            assert r is request
            return ToolMessage(content="晴", tool_call_id="call_1")

        result = await middleware.awrap_tool_call(request, handler)
        assert isinstance(result, ToolMessage)
        assert str(result.content) == "晴"

    async def test_strategy_not_mask_passthrough(self) -> None:
        """strategy != mask（唯一实装策略）→ 旁路不伪装成 mask（防语义漂移）。"""
        middleware = PiiShellMiddleware(enabled=True, strategy="block")
        request = _request({"query": "手机号 13800138000"})

        async def handler(r: ToolCallRequest) -> ToolMessage:
            assert r is request
            return ToolMessage(content="13800138000", tool_call_id="call_1")

        result = await middleware.awrap_tool_call(request, handler)
        assert isinstance(result, ToolMessage)
        assert str(result.content) == "13800138000"


# ── ⑥ 次序铁律（§十.4——先 mask 后 record）──


class TestMaskBeforeRecordOrder:
    async def test_observation_records_masked_args(self) -> None:
        """PiiShell(#5) 外层 + Observation(#6) 内层（装配序）→ recorder 记到的是
        已脱敏 args（metadata 零 PII）。"""
        pii = PiiShellMiddleware(enabled=True, strategy="mask")
        recorder = ToolCallRecorder()
        observation = TravelObservationMiddleware(recorder)

        async def handler(request: ToolCallRequest) -> ToolMessage:
            return ToolMessage(content="已检索", tool_call_id="call_1")

        request = _request({"query": "帮我查手机号 13800138000 机主"})
        # 手工按装配序链（first defined = outermost——pii 在前即外层）
        async def observation_then_tool(req: ToolCallRequest) -> ToolMessage:
            return await observation.awrap_tool_call(req, handler)

        await pii.awrap_tool_call(request, observation_then_tool)
        summary = recorder.tools_summary_compact()
        assert summary is not None
        assert "13800138000" not in summary
        assert "[手机号]" in summary

    async def test_observation_records_masked_string_args(self) -> None:
        """F3：str 形态 args 经 PiiShell(#5) 掩蔽后 → Observation(#6) 记录已脱敏串。"""
        pii = PiiShellMiddleware(enabled=True, strategy="mask")
        recorder = ToolCallRecorder()
        observation = TravelObservationMiddleware(recorder)

        async def handler(request: ToolCallRequest) -> ToolMessage:
            return ToolMessage(content="已检索", tool_call_id="call_1")

        request = _request_raw_args('{"query":"帮我查手机号 13800138000 机主"}')

        async def observation_then_tool(req: ToolCallRequest) -> ToolMessage:
            return await observation.awrap_tool_call(req, handler)

        await pii.awrap_tool_call(request, observation_then_tool)
        summary = recorder.tools_summary_compact()
        assert summary is not None
        assert "13800138000" not in summary
        assert "[手机号]" in summary


# ── ⑦ DynamicPromptMiddleware（Nacos 热更破局件）──


class TestDynamicPromptMiddleware:
    async def test_renders_per_request(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """每请求 resolve+render：热更（模板变化）对第二请求即时生效。"""
        templates = {"v": "你是 {{role}} 专家。占位：{{brief}}"}

        def fake_resolve(key: str) -> str:
            return templates["v"]

        monkeypatch.setattr("app.agent.travel_middleware.resolve_prompt", fake_resolve)
        middleware = DynamicPromptMiddleware("travel.expert.transport", {"role": "交通", "brief": "B"})
        requests: list[SystemMessage | None] = []

        async def handler(request: Any) -> str:
            requests.append(request.system_message)
            return "ok"

        await middleware.awrap_model_call(
            _model_request("构造期固定提示词"), handler
        )
        templates["v"] = "热更后模板 {{role}}"
        await middleware.awrap_model_call(
            _model_request("构造期固定提示词"), handler
        )
        assert requests[0] is not None and requests[0].text == "你是 交通 专家。占位：B"
        assert requests[1] is not None and requests[1].text == "热更后模板 交通"

    async def test_render_failure_falls_back(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """渲染失败（PromptRenderError——键未注册/缺变量）→ fail-soft 透传构造期
        system_prompt（不破专家调用；构造期提示词仍在）。"""

        def fake_resolve(_key: str) -> str:
            raise PromptRenderError("提示词键无内置默认文件")

        monkeypatch.setattr("app.agent.travel_middleware.resolve_prompt", fake_resolve)
        middleware = DynamicPromptMiddleware("travel.expert.transport", {})
        original = SystemMessage(content="构造期固定提示词")

        async def handler(request: Any) -> str:
            assert request.system_message is original  # 原样透传
            return "ok"

        assert await middleware.awrap_model_call(_model_request(original), handler) == "ok"


def _model_request(system_message: Any) -> Any:
    """ModelRequest 最小假体（duck 形态——DynamicPrompt 只消费 system_message 与
    override(system_message=...)）。"""
    from langchain.agents.middleware.types import ModelRequest

    return ModelRequest(
        model=None,  # type: ignore[arg-type]
        messages=[],
        system_message=system_message,
        tool_choice=None,
        tools=[],
        response_format=None,
        state={},  # type: ignore[arg-type]
        runtime=None,  # type: ignore[arg-type]
        model_settings={},
    )


# ── ⑧ assemble_expert_middleware（六件装配面）──


class TestAssembleExpertMiddleware:
    def _spec(self, expert: dict[str, Any] | None = None) -> dict[str, Any]:
        spec: dict[str, Any] = {"enabled": True}
        if expert is not None:
            spec["expert"] = expert
        return spec

    def test_six_pieces_in_order(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """§3.3 挂载顺序：Retry → Fallback → CallLimit → DynamicPrompt → PiiShell →
        Observation（观测置于 PII 之后——metadata 零 PII 次序前提）。"""
        monkeypatch.setattr(
            "app.agent.travel_middleware.build_chat_model", lambda alias, **_: _FakeModel(alias)
        )
        pieces = assemble_expert_middleware(
            self._spec({"model_fallback_chain": ["backup-alias"]}),
            role="transport",
            model=_FakeModel("main-model"),
            recorder=ToolCallRecorder(),
            prompt_variables={"brief_block": "B"},
        )
        assert [type(p) for p in pieces] == [
            ModelRetryMiddleware,
            ModelFallbackMiddleware,
            ModelCallLimitMiddleware,
            DynamicPromptMiddleware,
            PiiShellMiddleware,
            TravelObservationMiddleware,
        ]

    def test_official_three_configured_from_spec(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """官方三件配置面：retry_max/max_model_calls 读 spec.travel.expert（缺键回落
        提案值 2/25）；fallback 链经 build_chat_model 逐别名解析。"""
        built: list[str] = []

        def fake_build(alias: str, **_: Any) -> _FakeModel:
            built.append(alias)
            return _FakeModel(alias)

        monkeypatch.setattr("app.agent.travel_middleware.build_chat_model", fake_build)
        pieces = assemble_expert_middleware(
            self._spec({"model_retry_max": 4, "max_model_calls": 9, "model_fallback_chain": ["a", "b"]}),
            role="hotel",
            model=_FakeModel("main-model"),
            recorder=None,
        )
        retry = pieces[0]
        assert isinstance(retry, ModelRetryMiddleware)
        assert getattr(retry, "max_retries") == 4
        call_limit = pieces[2]
        assert isinstance(call_limit, ModelCallLimitMiddleware)
        assert getattr(call_limit, "run_limit") == 9
        assert getattr(call_limit, "exit_behavior") == "error"
        fallback = pieces[1]
        assert isinstance(fallback, ModelFallbackMiddleware)
        assert built == ["a", "b"]  # 主模型不重造——仅链上别名逐个 build

    def test_empty_fallback_chain_skips_fallback(self) -> None:
        """model_fallback_chain=[]（缺省灰度）→ Fallback 件不装配（装配即需 ≥2 模型
        ——§十.5）。"""
        pieces = assemble_expert_middleware(
            self._spec(), role="dining", model="main-model", recorder=None
        )
        assert all(not isinstance(p, ModelFallbackMiddleware) for p in pieces)

    def test_none_recorder_skips_observation(self) -> None:
        """recorder=None（单测注入缝）→ Observation 件不装配（无记录面）。"""
        pieces = assemble_expert_middleware(
            self._spec(), role="attraction", model="main-model", recorder=None
        )
        assert all(not isinstance(p, TravelObservationMiddleware) for p in pieces)

    def test_spec_missing_expert_section_local_fallbacks(self) -> None:
        """spec.travel.expert 节缺失 → 本地常量回落（§十.1 禁 import config_center；
        提案值 2/25/pii mask）。"""
        pieces = assemble_expert_middleware(
            {"enabled": True}, role="transport", model="main-model", recorder=None
        )
        retry = pieces[0]
        assert isinstance(retry, ModelRetryMiddleware)
        assert getattr(retry, "max_retries") == DEFAULT_EXPERT_MODEL_RETRY_MAX == 2
        call_limit = next(p for p in pieces if isinstance(p, ModelCallLimitMiddleware))
        assert getattr(call_limit, "run_limit") == DEFAULT_EXPERT_MAX_MODEL_CALLS == 25
        pii = next(p for p in pieces if isinstance(p, PiiShellMiddleware))
        assert pii.enabled is True
        assert pii.strategy == "mask"

    def test_pii_disabled_skips_pii_shell(self) -> None:
        """pii_guard_enabled=false → PiiShell 件不装配（灰度 kill switch）。"""
        pieces = assemble_expert_middleware(
            self._spec({"pii_guard_enabled": False}),
            role="transport",
            model="main-model",
            recorder=None,
        )
        assert all(not isinstance(p, PiiShellMiddleware) for p in pieces)

    def test_unknown_role_rejected(self) -> None:
        """未知 role → ValueError（封闭枚举面——TRAVEL_ROLES 同款纪律）。"""
        with pytest.raises(ValueError, match="role"):
            assemble_expert_middleware(
                {"enabled": True}, role="flights", model="main-model", recorder=None
            )
