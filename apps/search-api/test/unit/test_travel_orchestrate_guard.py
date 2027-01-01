"""unit 层：travel_orchestrate 真件装配护栏（钉定书 §四；批次 4 C 路统筹件）。

钉住的语义（契约溯源）：
- **FS 收窄**（§四逐字）：统筹暴露工具集恰为 ``{task, read_file}``——task 由
  SubAgentMiddleware 自带、read_file 由 FilesystemMiddleware(backend=StateBackend,
  tools=["read_file"]) 原地替换；写面（write_file/edit_file/delete/glob/grep/
  execute/ls）结构性零暴露（test_deepagents_guard 同款纪律，R8/R16 上游演进面）；
  read_file 必留真因=FS 大结果驱逐回读通道（ARCH §4.4）。
- **G3 缝=执行面注入**（批次 2 既有口径——真件轮测试经 configurable 注入执行面，
  direct ainvoke 桩环境零执行面）：``configurable["search_chain"]`` 为 SearchChain
  实例 → 真件路；缺席 → 批次 2 直通退化形态（帧序列/产出与桩轮逐字节一致——
  test_travel_stub_graphs 零改动保持绿的承载面；deep research 搜索链注入面同语义）。
- **四实例装配**（§3.1/§四）：create_sub_agent 编译 travel_expert_spec 产物 →
  TravelExpertGate 门控（预算闸/重派上限/失败隔离/落盘即持久化）→ task 工具派发；
  统筹收卡经 gate.outcome 缝（成功=卡 dump、失败=占位卡）→ 汇总 TripPlan.model_dump
  （bbox=已收卡坐标包络确定性推导；目的地+ISO 日期可解析才装配——反编造铁律，
  不可定 → travel_plan={} + errors 留痕 reason=plan_deferred）。
- **占位降级不阻塞**（§四）：单域异常→failed:true 占位行；空域→disclosures 出票
  标注（「空域=占位卡进 disclosures」）；全域失败→plan 诚实缺席不编造。
- **双闸**：步数闸 recursion_limit（spec.travel.orchestrate.recursion_limit 缺省 40
  本地回落，§十.1）+ 预算闸（gate task 前查 usage_collector——travel_experts 件）。

全 mock 零网络（unit 层纪律——scripted 假模型/假编译子代理/假 persist 注入）。
"""

import asyncio
import re
from collections.abc import Mapping
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from app.agent.nodes import travel_experts as experts_module
from app.agent.nodes import travel_orchestrate as orch
from app.agent.nodes.travel_experts import TravelExpertGate
from app.agent.tools.registry import SearchChain
from app.schemas.trip import (
    AttractionCard,
    AttractionExpertOutput,
    BookingInfo,
    DiningCard,
    DiningExpertOutput,
    GeoPoint,
    HotelCard,
    HotelExpertOutput,
    OperatingStatus,
    PriceInfo,
    Provenance,
    TransportCard,
    TransportExpertOutput,
)

TURN_ID = "c31b9d74-0000-4000-8000-000000000002"
THREAD_ID = "7d2f0a1e-0000-4000-8000-000000000001"
USER_ID = "00000000-0000-4000-8000-000000000001"

WRITE_FS_TOOLS = {"write_file", "edit_file", "delete", "glob", "grep", "execute", "ls"}


# ---- 假体（零网络）----


class _ScriptedOrchestratorModel(BaseChatModel):
    """脚本化统筹模型：首轮发四个 task 工具调用，收齐 ToolMessage 后汇总收尾。"""

    bound_tools: list[Any] = []
    invocations: int = 0

    def bind_tools(self, tools: Any, **kwargs: Any) -> "_ScriptedOrchestratorModel":
        self.bound_tools = list(tools)
        return self

    @property
    def _llm_type(self) -> str:
        return "scripted-travel-orchestrator"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> Any:
        from langchain_core.outputs import ChatGeneration, ChatResult

        self.invocations += 1
        recent = messages[-4:] if messages else []
        if any(isinstance(m, ToolMessage) for m in recent):
            message = AIMessage(content="四域回收完毕，按已有卡收尾。")
        else:
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "task",
                        "args": {
                            "description": f"调研 {role} 域",
                            "subagent_type": f"travel-{role}",
                        },
                        "id": f"call_{role}",
                        "type": "tool_call",
                    }
                    for role in ("transport", "hotel", "attraction", "dining")
                ],
            )
        return ChatResult(generations=[ChatGeneration(message=message)])


class _FakeCompiled:
    """假编译子代理（create_sub_agent 注入缝）：按域回脚本化结构化卡。"""

    def __init__(self, spec: Mapping[str, Any], scripted: dict[str, Any]) -> None:
        self.spec = dict(spec)
        self.invocations = 0
        self._scripted = scripted

    async def ainvoke(self, state: Any, config: Any = None, **kwargs: Any) -> dict[str, Any]:
        self.invocations += 1
        name = str(self.spec.get("name") or "")
        role = name.removeprefix("travel-")
        scenario = self._scripted.get(role)
        if isinstance(scenario, Exception):
            raise scenario
        return {
            "messages": [AIMessage(f"{role} 卡完成")],
            "structured_response": scenario,
        }


class _FakePersist:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def __call__(self, turn_id: str, domain: str, card: dict[str, Any]) -> None:
        self.calls.append((turn_id, domain, card))


class _StaticCollector:
    def __init__(self, total_tokens: int) -> None:
        self._total = total_tokens

    def total(self) -> dict[str, Any]:
        return {"total_tokens": self._total}


class _Noop:
    async def ainvoke(self, state: Any, config: Any = None) -> dict[str, Any]:
        return {"messages": [AIMessage("noop")], "structured_response": None}


# ---- 场景夹具 ----


def _bundles() -> dict[str, Any]:
    """四域脚本化捆绑卡（最小合法面——hotel/attraction 坐标供 bbox 包络推导）。"""
    return {
        "transport": TransportExpertOutput(
            transport=[
                TransportCard(
                    leg="outbound",
                    date="2027-05-01",
                    from_station="上海虹桥",
                    to_station="杭州东",
                    depart_time="08:00",
                    arrive_time="09:15",
                    carrier="中国铁路上海局",
                    trip_no="G7301",
                    price=PriceInfo(range="70-90", currency="CNY", source="12306", date="2026-12-31"),
                )
            ]
        ),
        "hotel": HotelExpertOutput(
            hotels=[
                HotelCard(
                    name="西湖假日",
                    check_in="2027-05-01",
                    check_out="2027-05-03",
                    address="杭州市西湖区南山路 1 号",
                    price=PriceInfo(range="400-500", currency="CNY", source="fliggy", date="2026-12-31"),
                    coord=GeoPoint(lng=120.15, lat=30.24),
                )
            ]
        ),
        "attraction": AttractionExpertOutput(
            attractions=[
                AttractionCard(
                    name="西湖",
                    city="杭州",
                    booking=BookingInfo(status="可当日购票"),
                    coord=GeoPoint(lng=120.13, lat=30.25),
                )
            ]
        ),
        "dining": DiningExpertOutput(
            dining=[
                DiningCard(
                    name="楼外楼",
                    city="杭州",
                    address="杭州市西湖区孤山路 30 号",
                    operating_status=OperatingStatus(
                        verified=True,
                        provenance=Provenance(source="amap", date="2026-12-31"),
                    ),
                )
            ]
        ),
    }


def _spec_state(enabled: bool = True) -> dict[str, Any]:
    return {
        "turn_id": TURN_ID,
        "thread_id": THREAD_ID,
        "user_id": USER_ID,
        "query": "5月1日到5月3日从上海出发去杭州玩3天",
        "mode": "travel",
        "spec": {"travel": {"enabled": enabled}},
        "query_lang": "zh",
        "travel_brief": {
            "complete": True,
            "l0_only": True,
            "fields": {
                "destination": {"value": "杭州", "confidence": 1.0},
                "travel_dates": {"value": "2027-05-01~2027-05-03", "confidence": 1.0},
            },
            "missing_fields": [],
            "assumptions": [],
        },
    }


def _real_config(**extra: Any) -> dict[str, Any]:
    """真件执行面（批次 2 既有口径——configurable 注入 SearchChain 即真件路）。"""
    configurable: dict[str, Any] = {
        "search_chain": SearchChain(sources=["tavily"], backup=None, degraded=False, detail="tavily")
    }
    configurable.update(extra)
    return {"configurable": configurable}


class _Env:
    """假体环境句柄（specs/persist/model/frames 四观察面）。"""

    def __init__(self) -> None:
        self.model = _ScriptedOrchestratorModel()
        self.specs: list[dict[str, Any]] = []
        self.persist = _FakePersist()
        self.frames: list[tuple[str, str, dict[str, Any] | None]] = []

    def stage_keys(self) -> list[str]:
        return [key for key, _status, _extra in self.frames]


def _patch_env(
    monkeypatch: pytest.MonkeyPatch,
    scripted: dict[str, Any] | None = None,
) -> _Env:
    """统筹假体环境（build_chat_model/create_sub_agent/persist/emit_stage 四缝注入）。"""
    env = _Env()
    bundles = scripted if scripted is not None else _bundles()

    def _fake_create_sub_agent(spec: Mapping[str, Any]) -> _FakeCompiled:
        env.specs.append(dict(spec))
        return _FakeCompiled(spec, bundles)

    monkeypatch.setattr(orch, "build_chat_model", lambda alias, **kw: env.model)
    monkeypatch.setattr(orch, "create_sub_agent", _fake_create_sub_agent)
    monkeypatch.setattr(experts_module, "persist_domain_card", env.persist)
    monkeypatch.setattr(orch, "emit_stage", lambda key, status, **kw: env.frames.append((key, status, kw.get("extra"))))
    return env


def _run_node(state: dict[str, Any], config: dict[str, Any] | None) -> dict[str, Any]:
    return asyncio.run(orch.travel_orchestrate(state, config))  # type: ignore[arg-type]


# ---- ① 关闸/无执行面退化（G3 承载面）----


class TestDisabledStubFallback:
    def test_enabled_false_stays_stub_path(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """enabled=false → 批次 2 直通退化（帧/产出与桩逐字节一致；零 LLM 零工具发放）。"""
        env = _patch_env(monkeypatch)
        update = _run_node(_spec_state(enabled=False), _real_config())
        assert env.model.invocations == 0  # 零 LLM
        assert env.specs == []  # 零编译子代理
        assert env.stage_keys() == ["orchestrate"] * 6  # running + 4 进度 + done
        cards = update["travel_domain_cards"]
        assert [c["domain"] for c in cards] == ["transport", "hotel", "attraction", "dining"]
        assert all(c.get("stub") is True for c in cards)
        assert update["travel_plan"] == {}
        assert update["travel_conflict_round"] == 0

    def test_no_execution_surface_stays_stub(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """enabled=true 但执行面缺席（direct ainvoke 桩环境——config 无 search_chain）
        → 直通退化（G3：test_travel_stub_graphs 零改动保持绿的承载语义）。"""
        env = _patch_env(monkeypatch)
        update = _run_node(_spec_state(True), None)
        assert env.model.invocations == 0
        assert all(c.get("stub") is True for c in update["travel_domain_cards"])


# ---- ② FS 收窄护栏（§四必交付）----


class TestFsNarrowingGuard:
    def test_exposed_tools_exactly_task_and_read_file(self) -> None:
        """统筹暴露工具集恰为 {task, read_file}（§四逐字；写面结构性零暴露）。"""
        model = GenericFakeChatModel(messages=iter([AIMessage(content="ok")]))
        agent = orch._build_orchestrator_agent(
            model=model,
            subagents=[
                {
                    "name": f"travel-{role}",
                    "description": "guard probe",
                    "runnable": TravelExpertGate(role, _Noop(), turn_id=None).runnable(),
                }
                for role in ("transport", "hotel", "attraction", "dining")
            ],
            system_prompt="统筹提示词",
        )
        tool_names = set(getattr(agent.nodes["tools"].bound, "tools_by_name", {}).keys())
        assert tool_names == {"task", "read_file"}
        assert tool_names & WRITE_FS_TOOLS == set()  # 写工具零暴露

    def test_read_file_present_for_fs_reread(self) -> None:
        """read_file 必留（FS 大结果驱逐回读通道——ARCH §4.4 真因）。"""
        model = GenericFakeChatModel(messages=iter([AIMessage(content="ok")]))
        agent = orch._build_orchestrator_agent(model=model, subagents=[], system_prompt="p")
        tool_names = set(getattr(agent.nodes["tools"].bound, "tools_by_name", {}).keys())
        assert "read_file" in tool_names


# ---- ③ 真件轮收卡/汇总/降级 ----


class TestRealRound:
    def test_harvest_four_cards_and_plan(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """真件轮收卡：四域 outcome ok → travel_domain_cards 四条 + travel_plan 汇总
        （bbox=坐标包络确定性推导；disclosures 空）。"""
        env = _patch_env(monkeypatch)
        update = _run_node(_spec_state(True), _real_config())
        cards = update["travel_domain_cards"]
        assert [c["domain"] for c in cards] == ["transport", "hotel", "attraction", "dining"]
        assert all(c["status"] == "ok" for c in cards)
        plan = update["travel_plan"]
        assert plan
        assert "杭州" in plan["title"]
        assert len(plan["transport"]) == 1
        assert len(plan["hotels"]) == 1
        assert len(plan["attractions"]) == 1
        assert len(plan["dining"]) == 1
        assert plan["disclosures"] == []
        assert plan["destination"]["name"] == "杭州"
        bbox = plan["destination"]["bbox"]
        assert bbox["sw"]["lng"] <= bbox["ne"]["lng"]
        assert plan["start_date"] == "2027-05-01"
        assert plan["end_date"] == "2027-05-03"
        assert len(env.specs) == 4  # 四实例 spec 齐备
        assert len(env.persist.calls) == 4  # 落盘即持久化×4（OQ-16 写侧）
        assert all(call[0] == TURN_ID for call in env.persist.calls)

    def test_expert_specs_shape(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """spec 工厂消费面：name=travel-<role>、response_format=域捆绑模型、prompt 渲
        染 brief_block、middleware=六件装配产物。"""
        env = _patch_env(monkeypatch)
        _run_node(_spec_state(True), _real_config())
        by_name = {spec["name"]: spec for spec in env.specs}
        assert set(by_name) == {"travel-transport", "travel-hotel", "travel-attraction", "travel-dining"}
        assert "杭州" in by_name["travel-transport"]["system_prompt"]  # brief_block 渲染
        assert isinstance(by_name["travel-transport"]["response_format"], type)
        assert by_name["travel-transport"]["middleware"]  # 六件非空

    def test_expert_failure_placeholder_non_blocking(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """单域异常 → failed:true 占位行；其余三域照常；disclosures 出票标注。"""
        scripted = _bundles()
        scripted["dining"] = RuntimeError("dining gateway down")
        _patch_env(monkeypatch, scripted)
        update = _run_node(_spec_state(True), _real_config())
        cards = {c["domain"]: c for c in update["travel_domain_cards"]}
        assert cards["dining"]["failed"] is True
        assert cards["transport"]["status"] == "ok"
        assert len(update["travel_plan"]["dining"]) == 0
        assert any("dining" in d and "未验证" in d for d in update["travel_plan"]["disclosures"])
        assert any(e.get("reason") == "expert_failed" for e in update["errors"])

    def test_all_domains_failed_defers_plan(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """全域失败 → travel_plan 诚实缺席（{}）+ errors 留痕 plan_deferred；占位四条。"""
        scripted = {role: RuntimeError("down") for role in ("transport", "hotel", "attraction", "dining")}
        _patch_env(monkeypatch, scripted)
        update = _run_node(_spec_state(True), _real_config())
        assert all(c["failed"] is True for c in update["travel_domain_cards"])
        assert update["travel_plan"] == {}
        assert any(e.get("reason") == "plan_deferred" for e in update["errors"])
        assert sum(1 for c in update["travel_domain_cards"] if c["failed"]) == 4

    def test_budget_exhausted_all_placeholder(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """预算闸（gate task 前查 usage_collector）超限 → 四域占位降级不阻塞。"""
        env = _patch_env(monkeypatch)
        collector = _StaticCollector(600_000)
        update = _run_node(_spec_state(True), _real_config(usage_collector=collector))
        assert all(c["failed"] is True for c in update["travel_domain_cards"])
        assert update["travel_plan"] == {}
        assert env.persist.calls == []  # 占位零落盘


# ---- ④ 配置面助手 ----


class TestGuards:
    def test_recursion_limit_default_and_override(self) -> None:
        assert orch._recursion_limit({}) == 40  # 提案值本地回落（§十.1）
        assert orch._recursion_limit({"orchestrate": {"recursion_limit": 7}}) == 7

    def test_brief_block_contains_destination_and_dates(self) -> None:
        block = orch._brief_block(_spec_state(True)["travel_brief"])
        assert "杭州" in block
        assert "2027-05-01" in block

    def test_brief_block_defensive_truncation(self) -> None:
        """投影侧防御截断（评审 P2-h 注入面兜底——值链路无长度帽时的提示词 token
        放大防线）：单值 >500 字符截断到帽值、数组 >10 项截到前 10 项；正常值
        原样透传（截断纯投影内部行为，零契约语义）。"""
        long_value = "长" * 2000
        big_list = [f"项{i}" for i in range(50)]
        brief = {
            "fields": {
                "origin": {"value": long_value, "source": "user"},
                "companion": {"value": big_list, "source": "user"},
                "destination": {"value": "杭州", "source": "user"},
            },
            "missing_fields": [],
            "assumptions": [],
        }
        block = orch._brief_block(brief)
        origin_line = next(line for line in block.splitlines() if line.startswith("- origin:"))
        assert len(origin_line.removeprefix("- origin:").strip()) == orch._BRIEF_VALUE_CAP
        companion_line = next(
            line for line in block.splitlines() if line.startswith("- companion:")
        )
        assert "项9" in companion_line and "项10" not in companion_line
        assert "杭州" in block  # 正常值原样

    def test_disclosure_line_wording(self) -> None:
        outcome = {"domain": "hotel", "status": "unverified", "failed": True}
        line = orch._disclosure_line(outcome)
        assert "hotel" in line and "未验证" in line

    def test_resolve_dates_iso_and_cn_fallback(self) -> None:
        """日期推导双形态：ISO 优先；中文月日回落取最近可达成行年份（确定性）。"""
        assert orch._resolve_dates("2027-05-01~2027-05-03") == ("2027-05-01", "2027-05-03")
        cn = orch._resolve_dates("5月1日到5月3日")
        assert cn is not None
        assert re.fullmatch(r"\d{4}-05-01", cn[0])
        assert re.fullmatch(r"\d{4}-05-03", cn[1])
        assert orch._resolve_dates("五一") is None  # 不可定→诚实缺席


# ---- ⑤ B4-07 确定性装配：days[] / budget（零 LLM）----

_PRICE_TRANSPORT = {"range": "70-90", "currency": "CNY", "source": "12306", "date": "2026-12-31"}
_PRICE_HOTEL = {"range": "400-500", "currency": "CNY", "source": "fliggy", "date": "2026-12-31"}
_PRICE_SPECIALTY = {"range": "80-300", "currency": "CNY", "source": "web", "date": "2026-12-31"}

_OUTBOUND_CARD: dict[str, Any] = {
    "leg": "outbound",
    "date": "2027-05-01",
    "from_station": "上海虹桥",
    "to_station": "杭州东",
    "depart_time": "08:00",
    "arrive_time": "09:00",
    "carrier": "中国铁路",
    "trip_no": "G7301",
    "price": dict(_PRICE_TRANSPORT),
    "recommended_arrival": "09:10",
}
_RETURN_CARD: dict[str, Any] = {
    "leg": "return",
    "date": "2027-05-03",
    "from_station": "杭州东",
    "to_station": "上海虹桥",
    "depart_time": "18:00",
    "arrive_time": "19:00",
    "carrier": "中国铁路",
    "trip_no": "G7308",
    "price": dict(_PRICE_TRANSPORT),
    "hard_cutoff": "17:30",
}
_HOTEL_CARD: dict[str, Any] = {
    "name": "西湖假日",
    "check_in": "2027-05-01",
    "check_out": "2027-05-03",
    "address": "杭州市西湖区南山路 1 号",
    "price": dict(_PRICE_HOTEL),
    "coord": {"lng": 120.15, "lat": 30.24},
}


def _attraction_card(name: str, visit_date: str | None, lng: float, lat: float) -> dict[str, Any]:
    card: dict[str, Any] = {
        "name": name,
        "city": "杭州",
        "booking": {"status": "可当日购票"},
        "coord": {"lng": lng, "lat": lat},
    }
    if visit_date is not None:
        card["visit_date"] = visit_date
    return card


def _dining_card(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "city": "杭州",
        "address": "杭州市西湖区孤山路 30 号",
        "operating_status": {
            "verified": True,
            "closed_days": [],
            "provenance": {"source": "amap", "date": "2026-12-31"},
        },
    }


def _specialty_card(name: str = "龙井") -> dict[str, Any]:
    return {
        "name": name,
        "origin": "杭州",
        "price": dict(_PRICE_SPECIALTY),
        "where_to_buy": "河坊街",
    }


def _card_outcome(domain: str, card: dict[str, Any]) -> dict[str, Any]:
    return {"domain": domain, "status": "ok", "card": card}


def _assembly_brief(
    *,
    budget: str | None = "3000元",
    dates: str = "2027-05-01~2027-05-03",
    pace: str | None = None,
) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "destination": {"value": "杭州", "confidence": 1.0},
        "travel_dates": {"value": dates, "confidence": 1.0},
    }
    if budget is not None:
        fields["budget"] = {"value": budget, "confidence": 1.0, "source": "l0"}
    if pace is not None:
        fields["pace"] = {"value": pace, "confidence": 1.0, "source": "l1"}
    return {"fields": fields, "missing_fields": [], "assumptions": []}


def _assembly_outcomes() -> list[dict[str, Any]]:
    return [
        _card_outcome("transport", {"transport": [dict(_OUTBOUND_CARD), dict(_RETURN_CARD)]}),
        _card_outcome("hotel", {"hotels": [dict(_HOTEL_CARD)]}),
        _card_outcome(
            "attraction",
            {
                "attractions": [
                    _attraction_card("西湖", "2027-05-01", 120.13, 30.25),
                    _attraction_card("灵隐寺", "2027-05-02", 120.10, 30.24),
                    _attraction_card("西溪湿地", "2027-05-03", 120.07, 30.27),
                ],
                "weather_hints": [],
            },
        ),
        _card_outcome(
            "dining",
            {"dining": [_dining_card("楼外楼")], "specialties": [_specialty_card()]},
        ),
    ]


class TestAssemblePlanDaysBudget:
    def test_days_archetypes_lead_anchor_and_slots(self) -> None:
        """B4-07：days 确定性装配——首尾日 arrival/departure（transport 锚点）、
        景点按 visit_date 落对应日 slot、每日恰一主锚（来自 attraction 卡）、
        dining/specialty 无日期轮转对位、pace 取自 brief/缺省 standard。"""
        plan, errors = orch._assemble_plan(_assembly_outcomes(), _assembly_brief(), "")
        assert errors == []
        assert plan is not None
        days = plan["days"]
        assert [d["date"] for d in days] == ["2027-05-01", "2027-05-02", "2027-05-03"]
        assert [d["archetype"] for d in days] == ["arrival", "city", "departure"]
        assert all(d["weekday"] for d in days)
        assert [d["lead_anchor"] for d in days] == ["西湖", "灵隐寺", "西溪湿地"]
        for day in days:
            names = [slot["name"] for slot in day["slots"]]
            assert day["lead_anchor"] in names
            assert names.count(day["lead_anchor"]) == 1
            assert day["attractions"] == names
        # 到达日首 slot 自动后移 ≥ recommended_arrival(09:10)+transfer(15)=09:25
        assert days[0]["slots"][0]["time"] >= "09:25"
        # 返程日单 slot 收口（满容量 r2 安全面见 TestReviewFixesDays）
        last_slot = days[2]["slots"][-1]
        assert (
            orch._hmin_of(last_slot["time"])
            + last_slot["duration_min"]
            + orch._TRANSFER_BUFFER_MIN
            <= orch._hmin_of("17:30")
        )
        assert days[0]["dining"] == ["楼外楼"]
        assert days[0]["specialties"] == ["龙井"]
        assert plan["pace"] == "standard"
        # 回灌幂等（TripPlan 模型合法性）
        from app.schemas.trip import TripPlan

        assert TripPlan.model_validate(plan).days[0].lead_anchor == "西湖"

    def test_budget_categories_sigma_and_stated_budget(self) -> None:
        """B4-07：budget.categories 从各卡价格上界确定性 Σ（按 category+币种+溯源
        分组合并）；statedBudget 溯源对来自 intake brief；overage 由 brief 预算值求。"""
        plan, errors = orch._assemble_plan(
            _assembly_outcomes(), _assembly_brief(budget="3000元"), ""
        )
        assert errors == []
        assert plan is not None
        budget = plan["budget"]
        by_category = {item["category"]: item for item in budget["categories"]}
        assert by_category["交通"]["amount"] == 180.0  # 去返程（70-90 上界 90×2）
        assert by_category["住宿"]["amount"] == 500.0  # 上界 500
        assert by_category["特产"]["amount"] == 300.0  # 上界 300
        assert "景点" not in by_category  # 无价卡不造金额（诚实缺席）
        for item in budget["categories"]:
            provenance = item["provenance"]
            assert provenance["source"] and re.fullmatch(r"\d{4}-\d{2}-\d{2}", provenance["date"])
        assert budget["stated_budget"] is not None
        assert budget["stated_budget"]["source"].startswith("intake_brief")
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", budget["stated_budget"]["date"])
        assert budget["overage_percent"] == 0.0  # 980 ≤ 3000 不超支

    def test_budget_overage_feeds_conflict_engine_r6(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """B4-07 验收：预算超支经装配进入 overagePercent → r6 规则真触发（days 面
        同步可达：白噪清干净，仅 r6 命中）。"""
        from app.agent.nodes.travel_conflict import conflict_check_node

        monkeypatch.setattr(
            "app.agent.nodes.travel_conflict.emit_stage", lambda *args, **kwargs: None
        )
        plan, errors = orch._assemble_plan(
            _assembly_outcomes(), _assembly_brief(budget="100元"), ""
        )
        assert errors == []
        assert plan is not None
        assert plan["budget"]["overage_percent"] > 0.15  # (980-100)/100 = 8.8
        result = asyncio.run(conflict_check_node()({"travel_plan": plan, "spec": {}}))
        rule_ids = {finding["rule_id"] for finding in result["travel_conflicts"]}
        assert rule_ids == {"r6"}

    def test_undated_cards_and_missing_budget_honest_absence(self) -> None:
        """无日期卡（景点/dining）按卡序确定性落位（不编造日期）；brief 无预算 →
        statedBudget 缺席 + overage 0.0 并在 assumptions 注明（反编造铁律）。"""
        outcomes = [
            _card_outcome("hotel", {"hotels": [dict(_HOTEL_CARD)]}),
            _card_outcome(
                "attraction",
                {"attractions": [_attraction_card("西湖", None, 120.13, 30.25)], "weather_hints": []},
            ),
            _card_outcome(
                "dining",
                {
                    "dining": [_dining_card("楼外楼"), _dining_card("知味观")],
                    "specialties": [],
                },
            ),
        ]
        brief = _assembly_brief(budget=None)
        plan1, errors1 = orch._assemble_plan(outcomes, brief, "")
        plan2, _ = orch._assemble_plan(outcomes, brief, "")
        assert errors1 == []
        assert plan1 is not None and plan1 == plan2  # 确定性（同输入同输出）
        days = plan1["days"]
        assert days[0]["lead_anchor"] == "西湖"  # 无日期卡落首日（卡序确定性）
        assert [d["lead_anchor"] for d in days[1:]] == ["", ""]
        assert days[0]["slots"][0]["name"] == "西湖"
        assert [d["dining"] for d in days] == [["楼外楼"], ["知味观"], []]
        budget = plan1["budget"]
        assert budget["stated_budget"] is None
        assert budget["overage_percent"] == 0.0
        assumptions = " ".join(plan1["assumptions"])
        assert "预算" in assumptions  # 不评估注明
        assert "日期" in assumptions  # 无日期卡分配假设注明

    def test_malformed_coord_card_skipped_not_crash(self) -> None:
        """F5：畸形 coord 卡跳过该卡 + errors 留痕 card_invalid（不炸整轮节点）。"""
        bad_hotel = {**_HOTEL_CARD, "name": "坏酒店", "coord": {"lng": 999.0, "lat": 30.2}}
        outcomes = [
            _card_outcome("hotel", {"hotels": [bad_hotel]}),
            _card_outcome(
                "attraction",
                {
                    "attractions": [_attraction_card("西湖", "2027-05-01", 120.13, 30.25)],
                    "weather_hints": [],
                },
            ),
        ]
        plan, errors = orch._assemble_plan(outcomes, _assembly_brief(), "")
        assert plan is not None
        assert plan["hotels"] == []  # 畸形卡跳过
        assert len(plan["attractions"]) == 1
        assert any(
            e.get("reason") == "card_invalid" and e.get("domain") == "hotel" for e in errors
        )

    def test_all_coords_malformed_defers_plan_with_errors(self) -> None:
        """F5：全部坐标卡畸形 → 无坐标包络 → plan_deferred（诚实缺席，仍不炸）。"""
        bad_hotel = {**_HOTEL_CARD, "coord": {"lng": "bad", "lat": 30.2}}
        bad_attraction = {
            **_attraction_card("西湖", "2027-05-01", 120.13, 30.25),
            "coord": {"lng": 120.1, "lat": 91.0},
        }
        outcomes = [
            _card_outcome("hotel", {"hotels": [bad_hotel]}),
            _card_outcome(
                "attraction", {"attractions": [bad_attraction], "weather_hints": []}
            ),
        ]
        plan, errors = orch._assemble_plan(outcomes, _assembly_brief(), "")
        assert plan is None
        reasons = [e.get("reason") for e in errors]
        assert "card_invalid" in reasons
        assert "plan_deferred" in reasons


# ---- ⑥ B4-13 装配段异常包络 + F6 日志脱敏 ----


class _BoomOrchestrator:
    async def ainvoke(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("upstream boom https://gw.example/sse?key=SECRETKEY123&token=TOK987\nnext")


class TestAssemblyEnvelopeAndLogSanitize:
    def test_compile_exception_degrades_to_placeholder_cards(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """B4-13：装配段（create_sub_agent 编译）异常 → 不穿出，四域占位卡 +
        errors orchestrator_failed + plan 诚实缺席 + 帧正常收口 done。"""
        env = _patch_env(monkeypatch)

        def _boom(spec: Mapping[str, Any]) -> Any:
            raise RuntimeError("compile boom")

        monkeypatch.setattr(orch, "create_sub_agent", _boom)
        update = _run_node(_spec_state(True), _real_config())
        cards = update["travel_domain_cards"]
        assert [c["domain"] for c in cards] == ["transport", "hotel", "attraction", "dining"]
        assert all(c.get("failed") is True for c in cards)
        assert update["travel_plan"] == {}
        assert any(e.get("reason") == "orchestrator_failed" for e in update["errors"])
        assert env.model.invocations == 0
        assert env.frames[-1][:2] == ("orchestrate", "done")

    def test_toolbuild_exception_degrades_to_placeholder_cards(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """B4-13：装配段（build_travel_tools）异常同样入包络（全链装配段受护）。"""
        env = _patch_env(monkeypatch)

        async def _boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("tool assembly boom")

        monkeypatch.setattr(orch, "build_travel_tools", _boom)
        update = _run_node(_spec_state(True), _real_config())
        assert all(c.get("failed") is True for c in update["travel_domain_cards"])
        assert any(e.get("reason") == "orchestrator_failed" for e in update["errors"])
        assert env.model.invocations == 0

    def test_main_loop_failure_warning_sanitizes_secret_and_controls(
        self, monkeypatch: pytest.MonkeyPatch, log_records: list[dict[str, Any]]
    ) -> None:
        """F6：统筹主循环失败 warning 先 redact_secret_query 后 sanitize_log_text。"""
        _patch_env(monkeypatch)
        monkeypatch.setattr(orch, "_build_orchestrator_agent", lambda **kw: _BoomOrchestrator())
        update = _run_node(_spec_state(True), _real_config())
        assert any(e.get("reason") == "orchestrator_failed" for e in update["errors"])
        messages = [
            rec["message"] for rec in log_records if "travel 统筹主循环失败" in rec["message"]
        ]
        assert messages
        assert "SECRETKEY123" not in messages[0]
        assert "TOK987" not in messages[0]
        assert "key=***" in messages[0]
        assert "\n" not in messages[0]


# ---- ⑦ 批次 4 收尾评审修复（P1×1 + P2×7 + P3×3——红绿锁）----


class TestReviewFixesBudgetUnits:
    """P1：预算量级单位换算（1.5万/5k/3000元/2万块）——无单位/不可解析不评估。"""

    def test_budget_amount_units(self) -> None:
        assert orch._parse_budget_amount("1.5万") == 15000.0
        assert orch._parse_budget_amount("5k") == 5000.0
        assert orch._parse_budget_amount("3000元") == 3000.0
        assert orch._parse_budget_amount("2万块") == 20000.0
        assert orch._parse_budget_amount("3000") is None  # 无单位→不评估
        assert orch._parse_budget_amount("大概不少钱") is None

    def test_budget_1_5_wan_does_not_trigger_r6(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """P1 红复现：1.5万 被当 1.5 元 → overage 封顶 10.0 → r6 误触发。"""
        from app.agent.nodes.travel_conflict import conflict_check_node

        monkeypatch.setattr(
            "app.agent.nodes.travel_conflict.emit_stage", lambda *args, **kwargs: None
        )
        plan, errors = orch._assemble_plan(
            _assembly_outcomes(), _assembly_brief(budget="1.5万"), ""
        )
        assert errors == []
        assert plan is not None
        budget = plan["budget"]
        assert budget["stated_budget"] is not None
        assert budget["overage_percent"] == 0.0  # 980 ≤ 15000 不超支
        result = asyncio.run(conflict_check_node()({"travel_plan": plan, "spec": {}}))
        rule_ids = {finding["rule_id"] for finding in result["travel_conflicts"]}
        assert "r6" not in rule_ids

    def test_budget_wan_stated_amount_math(self) -> None:
        """P1：stated 金额=15000（1.5万），overage 按 15000 精确计算。"""
        outcomes = _assembly_outcomes()
        hotel = {**_HOTEL_CARD, "price": {**_PRICE_HOTEL, "range": "14980"}}
        outcomes[1] = _card_outcome("hotel", {"hotels": [hotel]})
        plan, _ = orch._assemble_plan(outcomes, _assembly_brief(budget="1.5万"), "")
        assert plan is not None
        # CNY 合计 = 交通 180 + 住宿 14980 + 特产 300 = 15460 → (15460-15000)/15000
        assert plan["budget"]["overage_percent"] == pytest.approx(0.0307)

    def test_budget_unitless_not_evaluated(self) -> None:
        plan, errors = orch._assemble_plan(
            _assembly_outcomes(), _assembly_brief(budget="3000"), ""
        )
        assert errors == []
        assert plan is not None
        budget = plan["budget"]
        assert budget["stated_budget"] is None
        assert budget["overage_percent"] == 0.0
        assert any("预算" in a for a in plan["assumptions"])

    def test_l0_budget_value_flows_to_budget_assembly(self) -> None:
        """L0 产值（带单位串）→ _build_budget overage 端到端换算（裁决联动）。"""
        from app.agent.nodes.travel_intake import DEFAULT_INTAKE_RULES, extract_l0

        l0_fields, _ = extract_l0("去杭州玩3天预算1.5万", DEFAULT_INTAKE_RULES)
        assert l0_fields["budget"]["value"] == "1.5万"
        plan, errors = orch._assemble_plan(
            _assembly_outcomes(), _assembly_brief(budget=l0_fields["budget"]["value"]), ""
        )
        assert errors == []
        assert plan is not None
        assert plan["budget"]["overage_percent"] == 0.0  # 980 ≤ 15000

        tight_fields, _ = extract_l0("去杭州玩3天预算3000元", DEFAULT_INTAKE_RULES)
        assert tight_fields["budget"]["value"] == "3000元"
        outcomes = _assembly_outcomes()
        hotel = {**_HOTEL_CARD, "price": {**_PRICE_HOTEL, "range": "3500"}}
        outcomes[1] = _card_outcome("hotel", {"hotels": [hotel]})
        tight_plan, tight_errors = orch._assemble_plan(
            outcomes, _assembly_brief(budget=tight_fields["budget"]["value"]), ""
        )
        assert tight_errors == []
        assert tight_plan is not None
        # CNY 合计 = 交通 180 + 住宿 3500 + 特产 300 = 3980 → (3980-3000)/3000
        assert tight_plan["budget"]["overage_percent"] == pytest.approx(0.3267)


class TestReviewFixesDates:
    def test_cn_dates_explicit_year_kept(self) -> None:
        assert orch._resolve_dates("2026年5月1日至2026年5月3日") == (
            "2026-05-01",
            "2026-05-03",
        )
        assert orch._resolve_dates("2026年5月1日至5月3日") == ("2026-05-01", "2026-05-03")

    def test_explicit_year_plan_no_fake_year_assumption(self) -> None:
        brief = _assembly_brief(dates="2026年5月1日至2026年5月3日")
        plan, errors = orch._assemble_plan(_assembly_outcomes(), brief, "")
        assert errors == []
        assert plan is not None
        assert plan["start_date"] == "2026-05-01"
        assert plan["end_date"] == "2026-05-03"
        assert not any("年份未在 query 明示" in a for a in plan["assumptions"])

    def test_invalid_cn_date_degrades_none_not_raise(self) -> None:
        assert orch._resolve_dates("2月30日到3月2日") is None
        assert orch._resolve_dates("1月1日到2月30日") is None
        plan, errors = orch._assemble_plan(
            _assembly_outcomes(), _assembly_brief(dates="2月30日到3月2日"), ""
        )
        assert plan is None
        assert any(e.get("reason") == "plan_deferred" for e in errors)

    def test_assemble_plan_exception_enveloped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """P2-2：_assemble_plan 调用点入 B4-13 包络——异常不穿出，plan_deferred。"""
        _patch_env(monkeypatch)

        def _boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("assemble boom")

        monkeypatch.setattr(orch, "_assemble_plan", _boom)
        update = _run_node(_spec_state(True), _real_config())
        assert update["travel_plan"] == {}
        assert any(e.get("reason") == "plan_deferred" for e in update["errors"])


class TestReviewFixesDays:
    def test_departure_full_capacity_respects_hard_cutoff(self) -> None:
        """P2-3/P2-7：compact 放满 5 卡 + hard_cutoff 17:30——末 slot 结束 + 行李
        buffer ≤ hard_cutoff（倒推末 slot、其余向前排，零 r2 人为冲突）。"""
        outcomes = _assembly_outcomes()
        cards = [
            _attraction_card(f"景点{i}", "2027-05-03", 120.0 + i * 0.01, 30.2)
            for i in range(5)
        ]
        outcomes[2] = _card_outcome("attraction", {"attractions": cards, "weather_hints": []})
        plan, errors = orch._assemble_plan(outcomes, _assembly_brief(pace="compact"), "")
        assert errors == []
        assert plan is not None
        dep = next(d for d in plan["days"] if d["date"] == "2027-05-03")
        assert len(dep["slots"]) == 5
        last = dep["slots"][-1]
        end = orch._hmin_of(last["time"]) + last["duration_min"] + orch._TRANSFER_BUFFER_MIN
        assert end <= orch._hmin_of("17:30")
        times = [orch._hmin_of(slot["time"]) for slot in dep["slots"]]
        assert times == sorted(times)
        assert len(set(times)) == len(times)
        assert min(times) >= orch._SLOT_BASE_START_MIN

    def test_late_arrival_day_has_no_slots_and_cards_requeued(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """P2-4：23:50 到达 → 该日不排 slot（leadAnchor 空串诚实缺席）+ 卡转轮转。"""
        from app.agent.nodes.travel_conflict import conflict_check_node

        monkeypatch.setattr(
            "app.agent.nodes.travel_conflict.emit_stage", lambda *args, **kwargs: None
        )
        outbound = {**_OUTBOUND_CARD, "recommended_arrival": "23:50"}
        cards = [
            _attraction_card(f"景点{i}", "2027-05-01", 120.0 + i * 0.01, 30.2)
            for i in range(4)
        ]
        outcomes = [
            _card_outcome("transport", {"transport": [dict(outbound), dict(_RETURN_CARD)]}),
            _card_outcome("hotel", {"hotels": [dict(_HOTEL_CARD)]}),
            _card_outcome("attraction", {"attractions": cards, "weather_hints": []}),
            _card_outcome("dining", {"dining": [_dining_card("楼外楼")], "specialties": []}),
        ]
        plan, errors = orch._assemble_plan(outcomes, _assembly_brief(), "")
        assert errors == []
        assert plan is not None
        day0 = plan["days"][0]
        assert day0["archetype"] == "arrival"
        assert day0["slots"] == []
        assert day0["lead_anchor"] == ""
        placements = [slot["name"] for day in plan["days"] for slot in day["slots"]]
        assert sorted(placements) == sorted(f"景点{i}" for i in range(4))
        assert any("22:00" in a for a in plan["assumptions"])
        result = asyncio.run(conflict_check_node()({"travel_plan": plan, "spec": {}}))
        assert all(finding["rule_id"] != "r1" for finding in result["travel_conflicts"])


class TestReviewFixesPriceAndCurrency:
    def test_parse_price_upper_commas_and_units(self) -> None:
        def _price(range_text: str) -> PriceInfo:
            return PriceInfo(range=range_text, currency="CNY", source="web", date="2026-12-31")

        assert orch._parse_price_upper(_price("1,200")) == 1200.0
        assert orch._parse_price_upper(_price("1.5万")) == 15000.0
        assert orch._parse_price_upper(_price("¥1,200-1,800")) == 1800.0
        assert orch._parse_price_upper(_price("70-90")) == 90.0
        assert orch._parse_price_upper(_price("免费")) is None

    def test_price_thousands_in_budget(self) -> None:
        outcomes = _assembly_outcomes()
        hotel = {**_HOTEL_CARD, "price": {**_PRICE_HOTEL, "range": "1,200"}}
        outcomes[1] = _card_outcome("hotel", {"hotels": [hotel]})
        plan, errors = orch._assemble_plan(outcomes, _assembly_brief(), "")
        assert errors == []
        assert plan is not None
        by_category = {item["category"]: item for item in plan["budget"]["categories"]}
        assert by_category["住宿"]["amount"] == 1200.0

    def test_foreign_currency_excluded_from_total(self) -> None:
        outcomes = _assembly_outcomes()
        hkd = {
            **_specialty_card(),
            "price": {
                "range": "800-1000",
                "currency": "HKD",
                "source": "web",
                "date": "2026-12-31",
            },
        }
        outcomes[3] = _card_outcome(
            "dining", {"dining": [_dining_card("楼外楼")], "specialties": [hkd]}
        )
        plan, errors = orch._assemble_plan(outcomes, _assembly_brief(budget="1000元"), "")
        assert errors == []
        assert plan is not None
        budget = plan["budget"]
        # CNY 合计 = 交通 180 + 住宿 500 = 680 ≤ 1000（HKD 1000 不计入）
        assert budget["overage_percent"] == 0.0
        assert any("异币种报价未计入" in a for a in plan["assumptions"])
        currencies = {item["currency"] for item in budget["categories"]}
        assert "HKD" in currencies and "CNY" in currencies


class TestReviewFixesSmall:
    def test_out_of_range_visit_date_counted_separately(self) -> None:
        outcomes = _assembly_outcomes()
        outcomes[2] = _card_outcome(
            "attraction",
            {
                "attractions": [_attraction_card("越界景点", "2026-01-01", 120.1, 30.2)],
                "weather_hints": [],
            },
        )
        plan, errors = orch._assemble_plan(outcomes, _assembly_brief(), "")
        assert errors == []
        assert plan is not None
        assumptions = " ".join(plan["assumptions"])
        assert "越界" in assumptions
        assert "缺到访日期" not in assumptions
        placed = [slot["name"] for day in plan["days"] for slot in day["slots"]]
        assert "越界景点" in placed

    def test_slot_period_follows_clock_time(self) -> None:
        assert orch._slot_period_of(9) == "morning"
        assert orch._slot_period_of(13) == "afternoon"
        assert orch._slot_period_of(19) == "evening"
        assert orch._slot_period_of(23) == "night"
        outcomes = _assembly_outcomes()
        outbound = {**_OUTBOUND_CARD, "recommended_arrival": "13:10"}
        outcomes[0] = _card_outcome(
            "transport", {"transport": [dict(outbound), dict(_RETURN_CARD)]}
        )
        plan, _ = orch._assemble_plan(outcomes, _assembly_brief(), "")
        assert plan is not None
        day0 = plan["days"][0]
        assert day0["slots"][0]["time"] == "13:25"
        assert day0["slots"][0]["period"] == "afternoon"

    def test_specialty_invalid_card_domain_label(self) -> None:
        outcomes = _assembly_outcomes()
        outcomes[3] = _card_outcome(
            "dining",
            {
                "dining": [_dining_card("楼外楼")],
                "specialties": [{"name": "坏特产"}],  # 缺 origin/price/where_to_buy
            },
        )
        plan, errors = orch._assemble_plan(outcomes, _assembly_brief(), "")
        assert plan is not None
        assert any(
            e.get("reason") == "card_invalid" and e.get("domain") == "specialty"
            for e in errors
        )
