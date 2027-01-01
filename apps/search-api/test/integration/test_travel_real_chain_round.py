"""integration 层：travel 真件轮全链结构断言（批次 4 C 路——LLM/工具假体零物理外呼）。

链路（ask E 口径）：intake brief 直通 → 统筹派发（假体模型四 task）→ 四域卡回收
（注入一域失败验证占位降级）→ 冲突引擎 → writer 出票全链。

- **执行面缝**（批次 2 既有口径）：configurable 注入 SearchChain → 真件路；统筹/
  writer 的 LLM 面经 monkeypatch 注入假体（scripted 统筹模型/假流式 writer/假编译
  子代理/假 persist/假 register）——零物理外呼（integration 纪律：真依赖面=结构
  假体可注入的缝，物理外呼归 e2e 探针）；
- **冲突引擎**：确定性零 LLM 真件直跑（plan 缺 days → 密度/地理类规则零命中——
  引擎真跑、回路判据 round<3）；batch4 plan 由 orchestrate 汇总（bbox 坐标包络）；
- **G3**：桩轮退化语义由 unit 层锁死（test_travel_stub_graphs 零改动绿）——本文件
  只测真件路。
"""

import asyncio
import json
from collections.abc import Mapping
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from app.agent.graphs.travel import graph as travel_graph
from app.agent.nodes import travel_experts as experts_module
from app.agent.nodes import travel_orchestrate as orch
from app.agent.nodes import travel_writer as writer_module
from app.agent.tools.registry import SearchChain
from app.agent.travel_middleware import ToolCallRecorder
from app.schemas.trip import (
    AttractionCard,
    AttractionExpertOutput,
    BookingInfo,
    GeoPoint,
    HotelCard,
    HotelExpertOutput,
    PriceInfo,
    TransportCard,
    TransportExpertOutput,
)

TURN_ID = "c31b9d74-0000-4000-8000-00000000000a"
THREAD_ID = "7d2f0a1e-0000-4000-8000-00000000000b"
USER_ID = "00000000-0000-4000-8000-000000000001"

_QUERY = "5月1日到5月3日从上海出发去杭州玩3天，2位大人，预算5000元"


class _ScriptedOrchestratorModel(BaseChatModel):
    """脚本化统筹模型（unit 层同款——首轮四 task、收齐 ToolMessage 后收尾）。"""

    def bind_tools(self, tools: Any, **kwargs: Any) -> "_ScriptedOrchestratorModel":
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
            message: AIMessage = AIMessage(content="四域回收完毕，按已有卡收尾。")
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
    """假编译子代理（按域脚本化回卡；dining 注入失败验证占位降级）。"""

    def __init__(self, spec: Mapping[str, Any]) -> None:
        self.spec = dict(spec)

    async def ainvoke(self, state: Any, config: Any = None, **kwargs: Any) -> dict[str, Any]:
        role = str(self.spec.get("name") or "").removeprefix("travel-")
        if role == "dining":
            raise RuntimeError("dining gateway down（注入失败场景）")
        return {"messages": [AIMessage(f"{role} 卡完成")], "structured_response": _bundle_for(role)}


def _bundle_for(role: str) -> Any:
    if role == "transport":
        return TransportExpertOutput(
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
                    recommended_arrival="09:15",
                ),
                TransportCard(
                    leg="return",
                    date="2027-05-03",
                    from_station="杭州东",
                    to_station="上海虹桥",
                    depart_time="17:30",
                    arrive_time="18:40",
                    carrier="中国铁路上海局",
                    trip_no="G7308",
                    price=PriceInfo(range="70-90", currency="CNY", source="12306", date="2026-12-31"),
                    hard_cutoff="17:00",
                ),
            ]
        )
    if role == "hotel":
        return HotelExpertOutput(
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
        )
    return AttractionExpertOutput(
        attractions=[
            AttractionCard(
                name="西湖",
                city="杭州",
                visit_date="2027-05-01",
                booking=BookingInfo(status="可当日购票"),
                coord=GeoPoint(lng=120.13, lat=30.25),
            ),
            AttractionCard(
                name="灵隐寺",
                city="杭州",
                visit_date="2027-05-02",
                booking=BookingInfo(status="可当日购票"),
                coord=GeoPoint(lng=120.10, lat=30.24),
            ),
            AttractionCard(
                name="西溪湿地",
                city="杭州",
                visit_date="2027-05-03",
                booking=BookingInfo(status="可当日购票"),
                coord=GeoPoint(lng=120.07, lat=30.27),
            ),
        ]
    )


class _FakeWriterModel:
    """假流式 writer：astream 产 markdown 表格答案（记录 prompt 供提示词面断言）。"""

    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.configs: list[Any] = []

    async def astream(self, prompt_text: str, config: Any = None, **kwargs: Any):
        self.prompts.append(prompt_text)
        self.configs.append(config)
        for chunk in (
            "# 杭州 行程规划\n\n",
            "## 概要\n\n| 目的地 | 日期 |\n| --- | --- |\n| 杭州 | 2027-05-01 ~ 2027-05-03 |\n\n",
            "## 交通\n\n| 车次 | 出发 | 到达 |\n| --- | --- | --- |\n| G7301 | 上海虹桥 | 杭州东 [1] |\n",
        ):
            yield AIMessage(content=chunk)


class _FakeRegister:
    async def __call__(self, session_factory: Any, **kwargs: Any) -> list[dict[str, Any]]:
        artifact = kwargs["artifacts"][0]
        return [
            {
                "artifact_id": "22222222-2222-4222-8222-222222222222",
                "artifact_type": "trip",
                "filename": artifact.filename,
                "size_bytes": artifact.size_bytes,
                "content_type": artifact.content_type,
            }
        ]


def _travel_state() -> dict[str, Any]:
    return {
        "turn_id": TURN_ID,
        "thread_id": THREAD_ID,
        "user_id": USER_ID,
        "query": _QUERY,
        "mode": "travel",
        "spec": {"travel": {"enabled": True}},
        "query_lang": "zh",
    }


def _config() -> dict[str, Any]:
    return {
        "configurable": {
            "search_chain": SearchChain(sources=["tavily"], backup=None, degraded=False, detail="tavily"),
            "session_factory": object(),
            # B4-01/B4-03 评审修复回归面：TurnRunner 生产注入形态（turn_service
            # configurable 同块同名键）——真件轮两键在档、经图透传至叶节点
            # （fliggy entry enabled 形态=toolkit G3 门同判据；主测断言在档）。
            "mcp_snapshot": {
                "servers": {
                    "fliggy": {
                        "enabled": True,
                        "command_env": "FLIGGY_MCP_COMMAND",
                        "args_env": "FLIGGY_MCP_ARGS",
                    },
                    "amap": {"enabled": True, "timeout_s": 30},
                }
            },
            "travel_tool_recorder": ToolCallRecorder(),
        }
    }


@pytest.fixture
def fake_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> dict[str, Any]:
    """真件假体环境（统筹/writer LLM + 编译子代理 + persist + register 五缝）。"""
    writer_model = _FakeWriterModel()
    monkeypatch.setattr(orch, "build_chat_model", lambda alias, **kw: _ScriptedOrchestratorModel())
    monkeypatch.setattr(orch, "create_sub_agent", lambda spec: _FakeCompiled(spec))
    monkeypatch.setattr(experts_module, "persist_domain_card", _fake_persist)
    monkeypatch.setattr(writer_module, "build_chat_model", lambda alias, **kw: writer_model)
    monkeypatch.setattr(writer_module, "register_code_artifacts", _FakeRegister())
    monkeypatch.setattr(writer_module.sandbox_settings, "artifacts_dir", str(tmp_path))
    return {"writer_model": writer_model, "tmp_path": tmp_path}


async def _fake_persist(turn_id: str, domain: str, card: dict[str, Any]) -> None:
    return None


def _run_graph(fake_env: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []

    async def _run() -> dict[str, Any]:
        final: dict[str, Any] = {}
        async for chunk in travel_graph.astream(
            _travel_state(), config=_config(), stream_mode=["custom", "updates"]
        ):
            mode, payload = chunk
            if mode == "custom":
                events.append(payload if isinstance(payload, dict) else {"raw": payload})
            else:
                for node_update in (payload if isinstance(payload, dict) else {}).values():
                    if isinstance(node_update, dict):
                        final.update(node_update)
        return final

    return asyncio.run(_run()), events


def test_travel_real_chain_round(fake_env: dict[str, Any]) -> None:
    """真件轮全链：intake 直通 → 统筹四域回收（dining 注入失败=占位降级）→ 冲突引擎
    → writer 出票（表格答案 + trip artifact 登记行）。"""
    final, events = _run_graph(fake_env)

    # intake brief 直通（L0 全命中零 LLM——批次 2 真件）
    brief = final.get("travel_brief", {})
    assert brief.get("complete") is True
    assert brief.get("fields", {}).get("destination", {}).get("value") == "杭州"

    # 四域卡回收（含一域占位降级不阻塞全域）
    cards = {c["domain"]: c for c in final.get("travel_domain_cards", [])}
    assert set(cards) == {"transport", "hotel", "attraction", "dining"}
    assert cards["transport"]["status"] == "ok"
    assert cards["dining"]["failed"] is True

    # TripPlan 汇总（三域卡 + disclosures 出票标注；bbox 坐标包络）
    plan = final.get("travel_plan") or {}
    assert plan and plan.get("destination", {}).get("name") == "杭州"
    assert len(plan.get("transport") or []) == 2  # 往返双腿（outbound+return）
    assert {t.get("leg") for t in plan["transport"]} == {"outbound", "return"}
    assert any("dining" in d and "未验证" in d for d in plan.get("disclosures") or [])

    # B4-07 确定性装配：days[] 逐日骨架（arrival/city/departure）+ 每日恰一主锚
    days = plan.get("days") or []
    assert [d.get("date") for d in days] == ["2027-05-01", "2027-05-02", "2027-05-03"]
    assert [d.get("archetype") for d in days] == ["arrival", "city", "departure"]
    assert [d.get("lead_anchor") for d in days] == ["西湖", "灵隐寺", "西溪湿地"]
    for day in days:
        slot_names = [slot.get("name") for slot in day.get("slots") or []]
        assert slot_names.count(day["lead_anchor"]) == 1
    # 到达日首 slot 后移至 recommended_arrival(09:15)+transfer(15)=09:30 之后
    assert days[0]["slots"][0]["time"] >= "09:30"

    # B4-07 预算分类（各卡价格上界 Σ）+ statedBudget 溯源对 + 未超支
    budget = plan.get("budget") or {}
    amounts = {c.get("category"): c.get("amount") for c in budget.get("categories") or []}
    assert amounts.get("交通") == 180.0  # 往返 90×2
    assert amounts.get("住宿") == 500.0
    assert all(c.get("provenance", {}).get("source") for c in budget.get("categories") or [])
    assert budget.get("stated_budget") is not None
    assert budget.get("stated_budget", {}).get("source", "").startswith("intake_brief")
    assert budget.get("overage_percent") == 0.0  # 680 ≤ brief 预算 5000

    # 冲突引擎真件直跑（round 入口 +1；days 齐备 + 锚点安全 → 零冲突进 writer）
    assert final.get("travel_conflict_round") == 1
    assert final.get("travel_conflicts") == []
    assert final.get("travel_fixed") == 0

    # writer 出票（markdown 表格答案 + [n] 引用对账 + trip 登记行旁路捕获）
    answer = final.get("answer_md") or ""
    assert "## 交通" in answer and "G7301" in answer
    # dataSources 空（批次 4 卡面不带登记来源）→ [1] 越界机械剔除（反编造铁律）
    assert "[1]" not in answer
    assert final.get("travel_artifacts"), "trip 登记行应经 travel_artifacts 旁路捕获"
    write_done = [
        e for e in events if e.get("stage_key") == "write" and e.get("status") == "done"
    ]
    assert write_done and write_done[-1].get("extra") == {"citation_dropped": 1}

    # trip JSON 文件落盘（threads/{tid}/artifacts/trip_*.json）
    files = list(fake_env["tmp_path"].rglob("trip_*.json"))
    assert len(files) == 1

    # SSE 面结构（§7.4 travel 子集——零 sources/images）
    stage_keys = {str(e.get("stage_key")) for e in events if isinstance(e.get("stage_key"), str)}
    assert {"orchestrate", "conflict", "write"} <= stage_keys
    assert all(e.get("type") not in {"sources", "images"} for e in events)
    orchestrate_running = [
        e for e in events if e.get("stage_key") == "orchestrate" and e.get("status") == "running"
    ]
    first = orchestrate_running[0]
    domains = [entry["subtopic"] for entry in first["extra"]["subagents"]]
    assert domains == ["transport", "hotel", "attraction", "dining"]

    # B4-01/B4-03 回归（评审 P1）：TurnRunner 形态注入经图透传至 writer 叶节点——
    # mcp_snapshot（fliggy entry enabled 形态在档=toolkit G3 门同判据）与
    # travel_tool_recorder 同轮单实例；三 compact 键投影含/省口径真链路锁定。
    gen_config = (fake_env["writer_model"].configs or [{}])[0] or {}
    gen_configurable = gen_config.get("configurable") or {}
    assert (
        (gen_configurable.get("mcp_snapshot") or {}).get("servers", {}).get("fliggy", {}).get("enabled")
        is True
    )
    assert isinstance(gen_configurable.get("travel_tool_recorder"), ToolCallRecorder)
    gen_metadata = gen_config.get("metadata") or {}
    assert gen_metadata.get("mode") == "travel"
    assert "trip_plan_compact" in gen_metadata  # plan 投影（汇总面在档）
    trip_compact = json.loads(gen_metadata["trip_plan_compact"])
    assert trip_compact["days"] == 3  # B4-07 days 装配进入投影
    assert trip_compact["budget_total"] == 680  # 180+500（无价卡不造金额）
    assert "intake_brief_compact" in gen_metadata  # brief 同源形态
    assert "tools_summary_compact" not in gen_metadata  # 假体子代理零真工具调用→空记录省键
    assert gen_metadata.get("eval_answer") is True  # with_eval_metadata 产物保留（叠加面）


def test_travel_real_chain_writer_prompt_face(fake_env: dict[str, Any]) -> None:
    """writer 提示词面：trip_plan_json/brief_block/conflicts/max_chars 五占位符渲染。"""
    _run_graph(fake_env)
    prompt = fake_env["writer_model"].prompts[0]
    assert "{{" not in prompt  # 渲染后零残留占位符
    assert "杭州" in prompt
    assert "16000" in prompt
