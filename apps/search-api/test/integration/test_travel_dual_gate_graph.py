"""integration 层：travel 批次 5 双门状态注入三链（真编译图+注入——钉定书 §五.2；
先例 apps/search-api/test/integration/test_travel_conflict_loop_graph.py 状态注入形态）。

三链（钉定书 §五.2 逐字）：
1. **trip_approval 挂起-恢复链**：注入含 hard 未解冲突 TripPlan → 挂点路由
   （trip_approval_wait，conflicts 载荷在 state）→（approve 臂）START 条件入口直达
   travel_writer 出票帧序（重建链注入 plan/cards/conflicts——跳过 orchestrate/conflict）；
   （adjust 臂）selection 注入 → writer 消费改判面；
2. **域卡读侧注入链（OQ-16/D1）**：travel_domain_cards 注入（list 形态条目带 domain
   键）→ orchestrate 只对缺失域建门重派（env.specs 仅缺席域名）、在档域零重派；
   全域在档 → 零门零派发（注入卡直接进汇总装配）；
3. **intake 复检回挂链**：submit 后仍缺项 → 再挂（intake_action=await + intake_
   requested 载荷 → intake_wait 空操作终结）；timeout_assist 且目的地空 → 「缺目的地
   未规划」completed 收尾（END 臂、零 orchestrate——OQ-14/G2 落地面）；timeout_assist
   且目的地在场 → assist 兜底过门（assumptions 醒目标注）。

假体沿 test_travel_orchestrate_guard（orchestrate 四缝）与 loop-graph 先例（writer
流式假模型/artifact 登记）注入，零物理外呼；artifacts_dir 一律 patch 到 tmp_path（K2
纪律——防污染真实产物目录）。
"""

import sys
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver

from app.agent.graphs.travel import graph as travel_graph
from app.agent.nodes import travel_orchestrate as orch
from app.agent.nodes import travel_writer as writer_module
from app.agent.nodes.travel_experts import (
    AttractionExpertOutput,
    DiningExpertOutput,
    HotelExpertOutput,
    TransportExpertOutput,
)
from app.agent.tools.registry import SearchChain
from app.schemas.trip import (
    AttractionCard,
    BookingInfo,
    DiningCard,
    GeoPoint,
    HotelCard,
    OperatingStatus,
    PriceInfo,
    Provenance,
    TransportCard,
)
from test.integration.test_travel_conflict_loop_graph import (  # noqa: F401 —— 先例形态复用
    THREAD_ID as _LOOP_THREAD_ID,
    TURN_ID as _LOOP_TURN_ID,
    USER_ID as _LOOP_USER_ID,
    _FakeRegister,
    _FakeWriterModel,
    _configurable,
    _day,
    _plan,
    _slot,
)

TURN_ID = _LOOP_TURN_ID
THREAD_ID = _LOOP_THREAD_ID
USER_ID = _LOOP_USER_ID


# ── 链 1：trip_approval 挂起-恢复（approve/adjust 两臂）──


def _resume_state(choice: str, **extra: Any) -> dict[str, Any]:
    """阶段 2 注入态（TurnRunner resume 重建链注入面镜像——trip_rebuild 四键）。"""
    plan = _plan(
        [_day("2027-01-02", [_slot("灵隐寺", "09:30", lng=120.10)])],
    )
    state: dict[str, Any] = {
        "turn_id": TURN_ID,
        "thread_id": THREAD_ID,
        "user_id": USER_ID,
        "query": "杭州三日行程",
        "mode": "travel",
        "spec": {"travel": {"enabled": True}},
        "query_lang": "zh",
        "approval_choice": choice,
        "travel_brief": {
            "intent": "new_trip",
            "fields": {"destination": {"value": "杭州", "source": "user"}},
            "assumptions": [],
            "registry_version": "f6@test",
        },
        "travel_domain_cards": [],
        "travel_plan": plan,
        "travel_conflicts": [
            {"rule_id": "r7", "severity": "hard", "entities": ["attraction:灵隐寺"]}
        ],
        **extra,
    }
    return state


async def _run_from_start(state: dict[str, Any]) -> dict[str, Any]:
    """START 条件入口直跑（route_by_travel_resume 分派——恢复臂读 approval_choice）。"""
    graph = travel_graph.builder.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": THREAD_ID, **_configurable()}}
    node_seq: list[str] = []
    updates: dict[str, list[dict[str, Any]]] = {}
    async for _mode, payload in graph.astream(state, config=config, stream_mode=["updates"]):
        if isinstance(payload, dict):
            for node, update in payload.items():
                node_seq.append(str(node))
                if isinstance(update, dict):
                    updates.setdefault(str(node), []).append(update)
    snapshot = await graph.aget_state(config)
    return {
        "node_seq": node_seq,
        "updates": updates,
        "final_state": dict(snapshot.values),
    }


@pytest.mark.asyncio
async def test_trip_approval_resume_approve_goes_straight_to_writer(
    fake_writer_env: dict[str, Any],
) -> None:
    """approve 臂：直达 travel_writer（立项 §3.6 拓扑行「批准→resume→travel_writer」
    ——跳过 orchestrate/conflict；重建链 plan/conflicts 进 writer 提示词）。"""
    result = await _run_from_start(_resume_state("approve"))
    assert result["node_seq"] == ["travel_writer"]
    assert "travel_orchestrate" not in result["node_seq"]
    assert "conflict_check" not in result["node_seq"]
    answer = result["final_state"]["answer_md"]
    assert answer.strip()
    assert result["final_state"]["travel_artifacts"], "trip 登记行经 travel_artifacts 旁路捕获"
    # 重建链冲突标注进 writer 提示词（conflicts block——r7 留痕）
    prompt = fake_writer_env["writer_model"].prompts[0]
    assert "r7" in prompt


@pytest.mark.asyncio
async def test_trip_approval_resume_adjust_carries_selection(
    fake_writer_env: dict[str, Any],
) -> None:
    """adjust 臂：selection 注入（state 键——writer 改判面消费）直达 writer 出票。"""
    result = await _run_from_start(
        _resume_state("adjust", selection="opt-1", approval_note="改选高铁")
    )
    assert result["node_seq"] == ["travel_writer"]
    assert result["final_state"]["selection"] == "opt-1"
    assert result["final_state"]["answer_md"].strip()


# ── 链 2：域卡读侧注入（OQ-16/D1——orchestrate 只重派缺失域）──


class _ScriptedOrchestratorModel(BaseChatModel):
    """脚本化统筹模型（test_travel_orchestrate_guard 同款——首轮发 task 工具调用、
    收齐 ToolMessage 后收尾；roles 参数化供链 2「只派缺失域」断言）。"""

    bound_tools: list[Any] = []
    roles: list[Any] = []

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

        recent = messages[-4:] if messages else []
        if any(isinstance(m, ToolMessage) for m in recent):
            message = AIMessage(content="域回收完毕，按已有卡收尾。")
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
                    for role in self.roles
                ],
            )
        return ChatResult(generations=[ChatGeneration(message=message)])


class _FakeCompiled:
    def __init__(self, spec: Any, scripted: dict[str, Any]) -> None:
        self.spec = dict(spec)
        self._scripted = scripted

    async def ainvoke(self, state: Any, config: Any = None, **kwargs: Any):  # noqa: ARG002
        role = str(self.spec.get("name") or "").removeprefix("travel-")
        return {
            "messages": [AIMessage(f"{role} 卡完成")],
            "structured_response": self._scripted.get(role),
        }


class _FakePersist:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def __call__(self, turn_id: str, domain: str, card: dict[str, Any]) -> None:
        self.calls.append((turn_id, domain, card))


def _domain_bundles() -> dict[str, Any]:
    """四域脚本化捆绑卡（test_travel_orchestrate_guard._bundles 同源最小合法面）。"""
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


def _orchestrate_state(cards: list[dict[str, Any]] | None) -> dict[str, Any]:
    brief = {
        "intent": "new_trip",
        "fields": {
            "destination": {"value": "杭州", "source": "user"},
            "travel_dates": {"value": "2027-05-01~2027-05-03", "source": "user"},
            "budget": {"value": "5000元", "source": "user"},
        },
        "missing_fields": [],
        "assumptions": [],
        "registry_version": "f6@test",
    }
    state: dict[str, Any] = {
        "turn_id": TURN_ID,
        "thread_id": THREAD_ID,
        "user_id": USER_ID,
        "query": "杭州三日行程",
        "mode": "travel",
        "spec": {"travel": {"enabled": True}},
        "query_lang": "zh",
        "travel_brief": brief,
        "travel_domain_cards": cards if cards is not None else [],
    }
    return state


@pytest.mark.asyncio
async def test_domain_cards_partial_injection_redispatches_missing_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """部分域在档（transport/hotel ok）→ 只为缺失域建门（attraction/dining）——在档
    域零重派（OQ-16/D1 node 侧承载）。"""
    bundles = _domain_bundles()
    built_specs: list[dict[str, Any]] = []
    persist = _FakePersist()

    def _fake_create_sub_agent(spec: Any) -> _FakeCompiled:
        built_specs.append(dict(spec))
        return _FakeCompiled(spec, bundles)

    monkeypatch.setattr(orch, "build_chat_model", lambda alias, **kw: _ScriptedOrchestratorModel(roles=["attraction", "dining"]))
    monkeypatch.setattr(orch, "create_sub_agent", _fake_create_sub_agent)
    import app.agent.nodes.travel_experts as experts_module

    monkeypatch.setattr(experts_module, "persist_domain_card", persist)
    monkeypatch.setattr(
        orch, "emit_stage", lambda key, status, **kw: None
    )
    injected = [
        {"domain": "transport", "status": "ok", "card": {"transport": [{"trip_no": "G7301"}]}},
        {"domain": "hotel", "status": "ok", "card": {"hotels": [{"name": "西湖国宾馆"}]}},
    ]
    update = await orch.travel_orchestrate(
        _orchestrate_state(injected),
        {"configurable": {"search_chain": SearchChain(sources=["tavily"], backup=None, degraded=False, detail="tavily")}},
    )
    built_roles = {str(spec.get("name") or "").removeprefix("travel-") for spec in built_specs}
    # 只重派缺失域：建门域集=缺席域（attraction/dining），在档域零建门零重派
    assert built_roles == {"attraction", "dining"}
    outcomes = update["travel_domain_cards"]
    by_domain = {str(entry.get("domain")): entry for entry in outcomes}
    # 在档域条目原样保留（原样进汇总装配——零 LLM 零外呼）
    assert by_domain["transport"]["card"] == {"transport": [{"trip_no": "G7301"}]}
    assert by_domain["hotel"]["status"] == "ok"
    # 缺席域经真门面收卡
    assert by_domain["attraction"]["status"] == "ok"
    assert by_domain["dining"]["status"] == "ok"


@pytest.mark.asyncio
async def test_domain_cards_full_injection_skips_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """全域在档 → 零门零派发（todo 全空跳过统筹主循环——注入卡直接进汇总装配）。"""
    built_specs: list[dict[str, Any]] = []

    def _fake_create_sub_agent(spec: Any) -> _FakeCompiled:
        built_specs.append(dict(spec))
        return _FakeCompiled(spec, _domain_bundles())

    monkeypatch.setattr(orch, "build_chat_model", lambda alias, **kw: _ScriptedOrchestratorModel(roles=[]))
    monkeypatch.setattr(orch, "create_sub_agent", _fake_create_sub_agent)
    import app.agent.nodes.travel_experts as experts_module

    monkeypatch.setattr(experts_module, "persist_domain_card", _FakePersist())
    monkeypatch.setattr(orch, "emit_stage", lambda key, status, **kw: None)
    cards_map = {
        "transport": {"transport": [{"trip_no": "G7301"}]},
        "hotel": {"hotels": [{"name": "西湖国宾馆"}]},
        "attraction": {"attractions": [{"name": "西湖"}]},
        "dining": {"dining": [{"name": "楼外楼"}]},
    }
    from app.services.turn_service import domain_cards_map_to_list

    injected = domain_cards_map_to_list(cards_map)
    update = await orch.travel_orchestrate(
        _orchestrate_state(injected),
        {"configurable": {"search_chain": SearchChain(sources=["tavily"], backup=None, degraded=False, detail="tavily")}},
    )
    assert built_specs == []  # 零门零派发
    outcomes = {str(entry.get("domain")): entry for entry in update["travel_domain_cards"]}
    assert set(outcomes) == {"transport", "hotel", "attraction", "dining"}


# ── 链 3：intake 复检回挂（再挂/超时兜底收尾/assist 过门三臂）──


def _intake_resume_state(
    fields: dict[str, Any], *, timeout_assist: bool = False
) -> dict[str, Any]:
    registry = [
        {"key": "origin", "tier": 1},
        {"key": "destination", "tier": 1},
        {"key": "travel_dates", "tier": 1},
        {"key": "duration_days", "tier": 1},
        {"key": "party_size", "tier": 1},
        {"key": "budget", "tier": 1},
    ]
    return {
        "turn_id": TURN_ID,
        "thread_id": THREAD_ID,
        "user_id": USER_ID,
        "query": "杭州行程",
        "mode": "travel",
        "spec": {"travel": {"enabled": True}},
        "query_lang": "zh",
        "travel_brief": {
            "intent": "new_trip",
            "fields": dict(fields),
            "assumptions": [],
            "registry_version": "f6@test",
        },
        "intake_resume": {
            "brief": {
                "intent": "new_trip",
                "fields": dict(fields),
                "assumptions": [],
                "registry_version": "f6@test",
            },
            "registry_fields": registry,
            "timeout_assist": timeout_assist,
        },
        "travel_domain_cards": [],
    }


@pytest.mark.asyncio
async def test_intake_recheck_still_missing_resuspends_via_wait_node(
    fake_writer_env: dict[str, Any],
) -> None:
    """复检仍缺 tier1 → intake_requested 再挂 + intake_wait 空操作终结（图边真实
    走通——route_after_intake 挂点臂）。"""
    result = await _run_from_start(
        _intake_resume_state({"origin": {"value": "上海", "source": "user"}})
    )
    assert result["node_seq"] == ["travel_intake", "intake_wait"]
    final = result["final_state"]
    assert final["intake_action"] == "await"
    payload = final["intake_requested"]
    assert "destination" in payload["missing_fields"]
    assert payload["registry_version"]
    assert not final.get("travel_artifacts")


@pytest.mark.asyncio
async def test_intake_timeout_assist_destination_missing_wraps_up(
    fake_writer_env: dict[str, Any],
) -> None:
    """timeout_assist 且目的地空不可假设 → 「缺目的地未规划」completed 收尾（END
    臂——不重问不死循环不置 degraded；OQ-14/G2 落地面）。"""
    result = await _run_from_start(
        _intake_resume_state(
            {"origin": {"value": "上海", "source": "user"}}, timeout_assist=True
        )
    )
    assert result["node_seq"] == ["travel_intake"]
    final = result["final_state"]
    assert final.get("intake_wrapup") is True
    assert "缺目的地" in str(final.get("answer_md") or "")
    assert not final.get("degraded")
    assert "orchestrate" not in result["node_seq"]


@pytest.mark.asyncio
async def test_intake_timeout_assist_fills_and_proceeds_to_orchestrate(
    fake_writer_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """timeout_assist 且目的地在场 → assist 兜底过门（assumptions 醒目标注）进
    orchestrate（真编译图边——orchestrate 缝假体化零外呼）。"""
    built_specs: list[dict[str, Any]] = []

    def _fake_create_sub_agent(spec: Any) -> _FakeCompiled:
        built_specs.append(dict(spec))
        return _FakeCompiled(spec, _domain_bundles())

    monkeypatch.setattr(orch, "build_chat_model", lambda alias, **kw: _ScriptedOrchestratorModel(roles=["transport", "hotel", "attraction", "dining"]))
    monkeypatch.setattr(orch, "create_sub_agent", _fake_create_sub_agent)
    import app.agent.nodes.travel_experts as experts_module

    monkeypatch.setattr(experts_module, "persist_domain_card", _FakePersist())
    monkeypatch.setattr(orch, "emit_stage", lambda key, status, **kw: None)
    fields = {"destination": {"value": "杭州", "source": "extracted"}}
    result = await _run_from_start(_intake_resume_state(fields, timeout_assist=True))
    assert result["node_seq"][0] == "travel_intake"
    assert "travel_orchestrate" in result["node_seq"]
    brief = result["final_state"]["travel_brief"]
    assert brief["fields"]["origin"]["source"] == "assist"
    assert brief["assumptions"]
    assert brief.get("complete") is True


# ── writer 假体夹具（loop-graph 先例形态——K2 artifacts_dir patch）──


@pytest.fixture
def fake_writer_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> dict[str, Any]:
    writer_model = _FakeWriterModel()
    monkeypatch.setattr(writer_module, "build_chat_model", lambda alias, **kw: writer_model)
    monkeypatch.setattr(writer_module, "register_code_artifacts", _FakeRegister())
    monkeypatch.setattr(writer_module.sandbox_settings, "artifacts_dir", str(tmp_path))
    return {"writer_model": writer_model, "tmp_path": tmp_path}
