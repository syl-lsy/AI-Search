"""unit 层：travel 四专家装配 travel_expert_spec + TravelExpertGate（钉定书
`docs/research/travel-b4-interface-sheet-20261231.md` §三/§四——§九所有权表 B 路）。

钉住的语义（契约溯源）：
- **白名单精确相等**（立项 §3.2 表=guards.ROLE_TOOL_TABLES 单一事实源）：每专家
  暴露工具集 == 白名单（双向不多不少——越权零发放，结构性隔离不桩化；
  build_travel_tools 发放、factory 二次核验）；
- **写工具零暴露**：deepagents FS 写面（write_file/edit_file/delete/glob/grep/
  execute/ls）在四专家工具表中结构性缺席（专家 spec 只收 build_travel_tools 产物，
  零 FilesystemMiddleware——test_deepagents_guard 同款纪律）；
- **发放归属二次门**：`ensure_issued_tool_role`（toolkit.py:177）factory 消费面
  防御性核验——他域标注工具进本专家即拒（TravelToolRejectionError，不桩化）；
- **response_format=域捆绑模型**（钉定书 §二四卡：Transport/Hotel/Attraction/
  DiningExpertOutput——create_agent 单 schema 限制的捆绑面）；
- **TravelExpertGate**（§四）：
  - token 预算闸：每次 task 调用前查 configurable.usage_collector.total()
    ["total_tokens"] ≥ spec.travel.orchestrate.token_budget（缺省 500000 本地回落，
    §十.1）→ 固定收尾引导注、零 invoke inner；
  - 重派机械上限：同域第 ``1 + redispatch_max``（缺省 1）次之后的调用拒绝——
    固定拒绝注（钉定书 §四逐字）、零 invoke inner（确定性兜底，不依赖模型自觉）；
  - 失败隔离：ModelCallLimitExceededError（middleware #3 exit_behavior="error" 抛出）
    → failed:true 占位卡 ``{"domain","status":"unverified","failed":true}`` +
    errors 留痕 reason=model_call_limit；其余非取消异常 → 占位卡 + reason=
    expert_failed；``TurnCanceledSignal/CancelledError`` 穿透重抛；
  - 域卡落盘即持久化（OQ-16 写侧）：structured_response 过域捆绑模型（pydantic
    实例）→ 即时 ``persist_domain_card(turn_id, domain, card.model_dump())``
    （不攒批不待 END）；persist IO 失败 → reason=persist_failed 留痕、卡照常回传；
  - 占位降级面：structured_response 缺失/类型不符 → 占位卡（统一 ToolMessage 形态
    dict：messages + structured_response——deep ``_SubagentGate`` 先例）。

全 mock 零网络（unit 层纪律——build_travel_tools 假体注入、gate inner/persist 假体）。
"""

import asyncio
from typing import Any

import pytest
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool

from app.agent.guards import TurnCanceledSignal
from app.agent.tools.travel import toolkit
from app.agent.tools.travel.guards import (
    ROLE_TOOL_TABLES,
    TRAVEL_ROLES,
    ToolCallBudget,
    TravelToolRejectionError,
)
from app.agent.travel_middleware import (
    ToolCallRecorder,
    assemble_expert_middleware,
)
from app.agent.nodes.travel_experts import (
    EXPERT_OUTPUT_MODELS,
    TravelExpertGate,
    travel_expert_spec,
)
from app.schemas.trip import (
    AttractionExpertOutput,
    DiningExpertOutput,
    HotelExpertOutput,
    PriceInfo,
    TransportCard,
    TransportExpertOutput,
)

# deepagents FS 工具全集（filesystem.FsToolName 逐值）——写面/执行面=越权面
DEEPAGENTS_FS_TOOLS: frozenset[str] = frozenset(
    {"ls", "read_file", "write_file", "edit_file", "delete", "glob", "grep", "execute"}
)
WRITE_EXECUTE_FS_TOOLS: frozenset[str] = DEEPAGENTS_FS_TOOLS - {"read_file"}


# ── 假体（build_travel_tools 零网络发放——test_travel_toolkit 同款配方）──


class _FakeRegistry:
    """registry 假体：search/read 双链面（web_search/url_reader 消费）。"""

    async def search(self, query: str, source: str, **kwargs: Any) -> list[dict[str, Any]]:
        return []

    async def read(self, url: str, source: str, **kwargs: Any) -> str:
        return "正文"


def _spec() -> dict[str, Any]:
    return {"travel": {"enabled": True, "tool_limits": {"fliggy_search": 3, "amap_route": 2}}}


def _mcp_snapshot() -> dict[str, Any]:
    return {
        "servers": {
            "fliggy": {"enabled": True, "transport": "stdio", "timeout_s": 30},
            "amap": {"enabled": True, "transport": "http", "timeout_s": 12},
            "qweather": {"enabled": True, "transport": "rest", "timeout_s": 10},
        }
    }


async def _fliggy_loader() -> Any:
    return None  # 降格缺席形态（最小面+降级臂承接）


async def _build_toolset(role: str) -> Any:
    return await toolkit.build_travel_tools(
        role,
        spec=_spec(),
        registry=_FakeRegistry(),
        mcp_snapshot=_mcp_snapshot(),
        fliggy_loader=_fliggy_loader,
    )


class _FakeModel:
    """BaseChatModel 假体（只作 spec/gate 装配载荷，零 invoke）。"""


def _middleware(role: str, recorder: ToolCallRecorder | None = None) -> list[Any]:
    return assemble_expert_middleware({"enabled": True}, role=role, model=_FakeModel(), recorder=recorder)


def _transport_card() -> TransportCard:
    return TransportCard(
        leg="outbound",
        date="2027-01-10",
        from_station="上海虹桥",
        to_station="杭州东",
        depart_time="08:00",
        arrive_time="09:15",
        carrier="中国铁路上海局",
        trip_no="G7301",
        price=PriceInfo(range="70-90", currency="CNY", source="12306", date="2026-12-31"),
    )


class _FakeInner:
    """编译子代理假体：调用计数 + 注定结果/异常（gate 消费面）。"""

    def __init__(self, result: Any = None, exc: Exception | None = None) -> None:
        self.calls = 0
        self.result = result
        self.exc = exc
        self.last_config: Any = None

    async def ainvoke(self, state: Any, config: Any = None) -> Any:
        self.calls += 1
        self.last_config = config
        if self.exc is not None:
            raise self.exc
        return self.result


class _FakePersist:
    """persist_domain_card 注入缝假体（落盘调用捕获）。"""

    def __init__(self, exc: Exception | None = None) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.exc = exc

    async def __call__(self, turn_id: str, domain: str, card: dict[str, Any]) -> None:
        self.calls.append((turn_id, domain, card))
        if self.exc is not None:
            raise self.exc


class _FakeCollector:
    """usage_collector 假体（turn_service 轮级实例同 duck 面）。"""

    def __init__(self, total_tokens: int) -> None:
        self._total_tokens = total_tokens

    def total(self) -> dict[str, Any]:
        return {"total_tokens": self._total_tokens}


def _success_result() -> dict[str, Any]:
    return {
        "messages": [AIMessage("交通卡完成")],
        "structured_response": TransportExpertOutput(transport=[_transport_card()]),
    }


def _gate(
    inner: _FakeInner,
    *,
    travel_spec: dict[str, Any] | None = None,
    turn_id: str | None = "0f0e0d0c-0b0a-4938-8274-505050505050",
    persist: Any | None = None,
) -> TravelExpertGate:
    return TravelExpertGate(
        "transport",
        inner,
        travel_spec=travel_spec if travel_spec is not None else {},
        turn_id=turn_id,
        persist=persist if persist is not None else _FakePersist(),
    )


_EMPTY_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}


def _marked_tool(role: str, name: str = "fliggy_search") -> StructuredTool:
    """带发放归属标注的假工具（args_schema 必填——StructuredTool 契约面）。"""
    return StructuredTool(name=name, args_schema=_EMPTY_SCHEMA, coroutine=_fliggy_loader)


PLACEHOLDER_KEYS = {"domain", "status", "failed"}


def _assert_placeholder(result: dict[str, Any], domain: str = "transport") -> None:
    assert result["messages"], "占位降级必须带 ToolMessage 形态 note"
    card = result["structured_response"]
    assert card == {"domain": domain, "status": "unverified", "failed": True}
    assert set(card) == PLACEHOLDER_KEYS


# ── ① spec 工厂（§3.1）——白名单/写工具/越权/response_format ──


class TestTravelExpertSpec:
    @pytest.mark.parametrize("role", list(TRAVEL_ROLES))
    async def test_exposed_toolset_equals_whitelist_exactly(self, role: str) -> None:
        """每专家暴露工具集 == 白名单精确相等（双向：无缺失、无多发——§3.2 表）。"""
        toolset = await _build_toolset(role)
        spec = travel_expert_spec(
            role, model=_FakeModel(), toolset=toolset, middleware=_middleware(role), prompt_text=f"{role} 提示词"
        )
        exposed = {str(getattr(t, "name")) for t in spec["tools"]}
        assert exposed == set(ROLE_TOOL_TABLES[role])
        assert set(toolset.issued) == set(ROLE_TOOL_TABLES[role])  # 发放集同源

    @pytest.mark.parametrize("role", list(TRAVEL_ROLES))
    async def test_write_tools_zero_exposure(self, role: str) -> None:
        """写工具零暴露：FS 写面/执行面（write_file/edit_file/delete/glob/grep/
        execute/ls）结构性缺席（专家无 FilesystemMiddleware 装配位）。"""
        toolset = await _build_toolset(role)
        spec = travel_expert_spec(
            role, model=_FakeModel(), toolset=toolset, middleware=_middleware(role), prompt_text="p"
        )
        exposed = {str(getattr(t, "name")) for t in spec["tools"]}
        assert exposed & WRITE_EXECUTE_FS_TOOLS == set()

    def test_unknown_role_value_error(self) -> None:
        with pytest.raises(ValueError, match="role"):
            travel_expert_spec(
                "planner", model=_FakeModel(), toolset=None, middleware=[], prompt_text="p"
            )

    def test_issued_set_mismatch_rejected(self) -> None:
        """手搓 toolset 的 issued 集与白名单不符 → 结构性拒绝（越权零发放）。"""
        fake_tool = _marked_tool("transport")
        hand_toolset = toolkit.TravelToolset(
            role="transport",
            tools=[fake_tool],
            budget=ToolCallBudget({}),
            breakers={},
            issued=frozenset({"fliggy_search", "web_search"}),  # 与白名单不符（缺 2 多 0）
        )
        with pytest.raises(TravelToolRejectionError):
            travel_expert_spec(
                "transport", model=_FakeModel(), toolset=hand_toolset, middleware=[], prompt_text="p"
            )

    def test_foreign_role_tool_rejected(self) -> None:
        """发放归属二次门：hotel 标注工具进 transport spec → 拒（ensure_issued_tool_role）。"""
        hotel_tool = _marked_tool("hotel")
        hand_toolset = toolkit.TravelToolset(
            role="transport",
            tools=[hotel_tool],
            budget=ToolCallBudget({}),
            breakers={},
            issued=frozenset(ROLE_TOOL_TABLES["transport"]),
        )
        with pytest.raises(TravelToolRejectionError):
            travel_expert_spec(
                "transport", model=_FakeModel(), toolset=hand_toolset, middleware=[], prompt_text="p"
            )

    @pytest.mark.parametrize(
        ("role", "bundle"),
        [
            ("transport", TransportExpertOutput),
            ("hotel", HotelExpertOutput),
            ("attraction", AttractionExpertOutput),
            ("dining", DiningExpertOutput),
        ],
    )
    async def test_response_format_domain_bundle(self, role: str, bundle: type) -> None:
        """response_format=域捆绑模型（§二四卡逐一对应；name=travel-<role>）。"""
        assert EXPERT_OUTPUT_MODELS[role] is bundle
        toolset = await _build_toolset(role)
        middleware = _middleware(role)
        spec = travel_expert_spec(
            role, model=_FakeModel(), toolset=toolset, middleware=middleware, prompt_text="p"
        )
        assert spec["response_format"] is bundle
        assert spec["name"] == f"travel-{role}"
        assert isinstance(spec["description"], str) and spec["description"]
        assert spec["system_prompt"] == "p"
        assert spec["model"] is not None
        assert spec["middleware"] == middleware  # 装配产物原样进 spec（§3.1 键面）

    async def test_middleware_passthrough_identity(self) -> None:
        toolset = await _build_toolset("hotel")
        middleware = _middleware("hotel", recorder=ToolCallRecorder())
        spec = travel_expert_spec(
            "hotel", model=_FakeModel(), toolset=toolset, middleware=middleware, prompt_text="p"
        )
        assert spec["middleware"] is middleware  # 列表原样（浅拷贝不重建——deep 先例）


# ── ② TravelExpertGate（§四）——预算闸/重派上限/失败隔离/熔断占位/落盘即持久化 ──


class TestGateBudgetGate:
    async def test_budget_exhausted_rejected_before_invoke(self) -> None:
        """usage_collector.total()["total_tokens"] ≥ token_budget → 固定收尾引导注、
        零 invoke inner（configurable 注入面 turn_service.py:5590 同缝）。"""
        inner = _FakeInner(result=_success_result())
        gate = _gate(inner)
        config = {"configurable": {"usage_collector": _FakeCollector(500_000)}}
        result = await gate.run({}, config)
        assert inner.calls == 0  # 零外呼零 invoke inner
        assert "预算" in str(result["messages"][0].content)
        assert "收尾" in str(result["messages"][0].content)
        _assert_placeholder(result)

    async def test_budget_below_limit_invokes_inner(self) -> None:
        inner = _FakeInner(result=_success_result())
        gate = _gate(inner)
        config = {"configurable": {"usage_collector": _FakeCollector(499_999)}}
        await gate.run({}, config)
        assert inner.calls == 1

    async def test_budget_threshold_from_travel_spec(self) -> None:
        """spec.travel.orchestrate.token_budget 轮内快照可调（缺省 500000 本地回落）。"""
        inner = _FakeInner(result=_success_result())
        gate = _gate(inner, travel_spec={"orchestrate": {"token_budget": 100}})
        config = {"configurable": {"usage_collector": _FakeCollector(100)}}
        result = await gate.run({}, config)
        assert inner.calls == 0
        assert "预算" in str(result["messages"][0].content)

    async def test_no_collector_no_budget_trip(self) -> None:
        """无 usage_collector 注入面（Studio 直跑）→ 跳过预算检查（deep_guards 同口径）。"""
        inner = _FakeInner(result=_success_result())
        gate = _gate(inner)
        await gate.run({}, {"configurable": {}})
        assert inner.calls == 1


class TestGateRedispatchCap:
    async def test_third_call_rejected_with_fixed_note(self) -> None:
        """同域第 1+redispatch_max（缺省 1）次之后的调用拒绝（固定拒绝注、零 invoke）。"""
        inner = _FakeInner(result=_success_result())
        gate = _gate(inner)
        ok_note = await gate.run({}, {"configurable": {}})
        ok_note2 = await gate.run({}, {"configurable": {}})
        assert inner.calls == 2  # 首发 + 1 次重派
        third = await gate.run({}, {"configurable": {}})
        assert inner.calls == 2  # 第三次零 invoke
        assert "重派上限已用尽" in str(third["messages"][0].content)
        _assert_placeholder(third)
        assert ok_note is not None and ok_note2 is not None

    async def test_redispatch_max_zero_from_spec(self) -> None:
        """redispatch_max=0（spec.travel.orchestrate 轮内快照）→ 第二次即拒。"""
        inner = _FakeInner(result=_success_result())
        gate = _gate(inner, travel_spec={"orchestrate": {"redispatch_max": 0}})
        await gate.run({}, {"configurable": {}})
        assert inner.calls == 1
        second = await gate.run({}, {"configurable": {}})
        assert inner.calls == 1
        assert "重派上限已用尽" in str(second["messages"][0].content)


class TestGateOutcomePreservation:
    """B4-04 评审修复（P1）：拒绝臂（重派上限/预算闸）守卫式——已收终态（ok 卡，
    且已按 OQ-16 落盘）不被 failed 占位覆写（「按已有结果收尾」的拒绝注语义与
    outcome 一致；下游 _assemble_plan 不丢已验证域）；outcome 已在时进度帧重放
    done 不发 failed（前端四域进度不被已成功域翻黑）。首次拒绝（outcome=None）
    行为不变=占位+failed。"""

    async def test_rejected_redispatch_keeps_ok_outcome(self) -> None:
        inner = _FakeInner(result=_success_result())
        gate = _gate(inner)
        await gate.run({}, {"configurable": {}})  # 首发 ok
        await gate.run({}, {"configurable": {}})  # 重派额度内（1+redispatch_max=2 次放行）
        assert inner.calls == 2
        third = await gate.run({}, {"configurable": {}})  # 第三次拒绝
        assert inner.calls == 2
        assert "重派上限已用尽" in str(third["messages"][0].content)  # 拒绝注回喂语义不变
        assert gate.outcome is not None and gate.outcome.get("status") == "ok"  # 修复前被覆写=红
        assert gate.outcome.get("failed") is not True

    async def test_budget_reject_keeps_ok_outcome(self) -> None:
        """预算闸拒绝臂同病同修：首发成功后超限拒绝不丢卡。"""
        inner = _FakeInner(result=_success_result())
        gate = _gate(inner, travel_spec={"orchestrate": {"token_budget": 100}})
        collector = _FakeCollector(50)
        await gate.run({}, {"configurable": {"usage_collector": collector}})  # 首发 ok（50<100）
        assert gate.outcome is not None and gate.outcome.get("status") == "ok"
        collector._total_tokens = 200  # 同轮累计超阈（重派调用前查闸——run 步骤 1 先于步骤 2）
        result = await gate.run({}, {"configurable": {"usage_collector": collector}})
        assert "预算" in str(result["messages"][0].content)
        assert gate.outcome is not None and gate.outcome.get("status") == "ok"
        assert gate.outcome.get("failed") is not True

    async def test_first_time_reject_still_placeholder_and_failed(self) -> None:
        """outcome=None（首次调用即拒绝——预算闸臂，无已收卡）行为不变：占位卡 +
        failed 帧（回归面）。"""
        statuses: list[str] = []
        inner = _FakeInner(result=_success_result())
        gate = TravelExpertGate(
            "transport",
            inner,
            travel_spec={"orchestrate": {"token_budget": 100}},
            turn_id="0f0e0d0c-0b0a-4938-8274-505050505050",
            persist=_FakePersist(),
            status_cb=lambda role, status: statuses.append(status),
        )
        result = await gate.run({}, {"configurable": {"usage_collector": _FakeCollector(200)}})
        _assert_placeholder(result)
        assert gate.outcome == {"domain": "transport", "status": "unverified", "failed": True}
        assert statuses == ["failed"]

    async def test_reject_after_ok_replays_done_not_failed(self) -> None:
        statuses: list[str] = []
        inner = _FakeInner(result=_success_result())
        gate = TravelExpertGate(
            "transport",
            inner,
            travel_spec={"orchestrate": {"redispatch_max": 0}},
            turn_id="0f0e0d0c-0b0a-4938-8274-505050505050",
            persist=_FakePersist(),
            status_cb=lambda role, status: statuses.append(status),
        )
        await gate.run({}, {"configurable": {}})  # 首发 ok → running/done
        assert statuses == ["running", "done"]
        await gate.run({}, {"configurable": {}})  # 拒绝（outcome 已在）→ 重放 done
        assert statuses == ["running", "done", "done"]  # 不发 failed（修复前=done,failed 红）


class TestGateFailureIsolation:
    async def test_model_call_limit_converts_to_placeholder(self) -> None:
        """ModelCallLimit 熔断转占位降级：middleware #3 exit_behavior='error' 抛出 →
        failed:true 占位卡 + errors 留痕 reason=model_call_limit（立项 §3.5）。"""
        inner = _FakeInner(exc=ModelCallLimitExceededError(0, 2, None, 25))
        persist = _FakePersist()
        gate = _gate(inner, persist=persist)
        result = await gate.run({}, {"configurable": {}})
        _assert_placeholder(result)
        assert gate.errors == [
            {"stage": "orchestrate", "reason": "model_call_limit", "domain": "transport"}
        ]
        assert persist.calls == []  # 占位卡零落盘

    async def test_inner_exception_isolated_with_trace(self) -> None:
        """非取消异常 → 占位卡 + errors 留痕 expert_failed（失败隔离不阻断统筹）。"""
        inner = _FakeInner(exc=RuntimeError("网关 500"))
        gate = _gate(inner)
        result = await gate.run({}, {"configurable": {}})
        _assert_placeholder(result)
        assert gate.errors == [
            {
                "stage": "orchestrate",
                "reason": "expert_failed",
                "domain": "transport",
                "error": "RuntimeError",
            }
        ]

    @pytest.mark.parametrize(
        "canceled",
        [TurnCanceledSignal("user canceled"), asyncio.CancelledError()],
    )
    async def test_cancel_signals_pass_through(self, canceled: Exception) -> None:
        """TurnCanceledSignal/CancelledError 穿透重抛（取消非故障——deep gate 同口径）。"""
        inner = _FakeInner(exc=canceled)
        gate = _gate(inner)
        with pytest.raises(type(canceled)):
            await gate.run({}, {"configurable": {}})


class TestGatePersistAndPassthrough:
    async def test_success_passthrough_and_persist_immediately(self) -> None:
        """校验通过的卡即时落盘（落盘即持久化——OQ-16：不攒批不待 END）+ 结果原样回传。

        persist 载荷=域捆绑模型 model_dump()（钉定书 §四逐字——卡=域捆绑整体，
        域卡 map 单键下挂该域捆绑 dump 形态）。"""
        inner = _FakeInner(result=_success_result())
        persist = _FakePersist()
        gate = _gate(inner, persist=persist)
        result = await gate.run({}, {"configurable": {}})
        assert result is inner.result  # 回传原样（占位零介入）
        expected_bundle = _success_result()["structured_response"].model_dump()
        assert persist.calls == [
            ("0f0e0d0c-0b0a-4938-8274-505050505050", "transport", expected_bundle)
        ]

    async def test_wrong_structured_response_type_placeholder(self) -> None:
        """structured_response 非 role 捆绑模型实例（dict/他域模型）→ 占位卡。"""
        inner = _FakeInner(
            result={
                "messages": [AIMessage("随意文本")],
                "structured_response": {"transport": []},  # 非 pydantic 实例
            }
        )
        gate = _gate(inner)
        result = await gate.run({}, {"configurable": {}})
        _assert_placeholder(result)
        assert gate.errors == [
            {"stage": "orchestrate", "reason": "card_invalid", "domain": "transport"}
        ]

    async def test_missing_structured_response_placeholder(self) -> None:
        inner = _FakeInner(result={"messages": [AIMessage("无结构化回传")]})
        gate = _gate(inner)
        result = await gate.run({}, {"configurable": {}})
        _assert_placeholder(result)

    async def test_persist_failure_traced_card_still_returned(self) -> None:
        """落盘 IO 失败 → reason=persist_failed 留痕（含异常型名）；卡照常回传（零丢失）。"""
        inner = _FakeInner(result=_success_result())
        persist = _FakePersist(exc=RuntimeError("db down"))
        gate = _gate(inner, persist=persist)
        result = await gate.run({}, {"configurable": {}})
        assert result is inner.result
        assert persist.calls != []
        assert gate.errors == [
            {
                "stage": "orchestrate",
                "reason": "persist_failed",
                "domain": "transport",
                "error": "RuntimeError",
            }
        ]

    async def test_no_turn_id_skips_persist(self) -> None:
        """turn_id 缺席（Studio 直跑无库面）→ 跳过落盘、成功照常。"""
        inner = _FakeInner(result=_success_result())
        persist = _FakePersist()
        gate = TravelExpertGate(
            "transport", inner, travel_spec={}, turn_id=None, persist=persist
        )
        result = await gate.run({}, {"configurable": {}})
        assert result is inner.result
        assert persist.calls == []

    async def test_runnable_seam_awaitable(self) -> None:
        """gate.runnable() 可直接 ainvoke（route C subagents=[{runnable}] 消费面）。"""
        inner = _FakeInner(result=_success_result())
        gate = _gate(inner)
        runnable = gate.runnable()
        result = await runnable.ainvoke({}, {"configurable": {}})
        assert result is inner.result
        assert getattr(runnable, "inner", None) is gate  # 内省 seam（deep _SubagentGate 同款）


class TestGateOutcomeSeam:
    """统筹收卡缝（批次 4 C 路 orchestrate 供料——outcome/status_cb 纯增量）。"""

    async def test_success_outcome_carries_card_dump(self) -> None:
        inner = _FakeInner(result=_success_result())
        gate = _gate(inner)
        await gate.run({}, {"configurable": {}})
        assert gate.outcome == {
            "domain": "transport",
            "status": "ok",
            "card": _success_result()["structured_response"].model_dump(),
        }

    async def test_failure_outcome_is_placeholder(self) -> None:
        inner = _FakeInner(exc=ModelCallLimitExceededError(0, 2, None, 25))
        gate = _gate(inner)
        await gate.run({}, {"configurable": {}})
        assert gate.outcome == {"domain": "transport", "status": "unverified", "failed": True}

    async def test_status_cb_sequence(self) -> None:
        events: list[tuple[str, str]] = []
        inner = _FakeInner(result=_success_result())
        gate = TravelExpertGate(
            "transport",
            inner,
            travel_spec={},
            turn_id=None,
            status_cb=lambda role, status: events.append((role, status)),
        )
        await gate.run({}, {"configurable": {}})
        assert events == [("transport", "running"), ("transport", "done")]
        # 失败路径序列（model_call_limit → failed）
        events.clear()
        gate2 = TravelExpertGate(
            "hotel",
            _FakeInner(exc=ModelCallLimitExceededError(0, 1, None, 25)),
            travel_spec={},
            turn_id=None,
            status_cb=lambda role, status: events.append((role, status)),
        )
        await gate2.run({}, {"configurable": {}})
        assert events == [("hotel", "running"), ("hotel", "failed")]
