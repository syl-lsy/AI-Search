"""unit 层：travel 批次 2 第一段——TravelState 投影 + travel 子图桩 + GRAPH_REGISTRY/routing/langgraph.json 接入。

契约锚点（api.md v1.67 §7.4 travel 序列 :1424-1442 / ADR-012 registry+routing 两步接入
第四例 / R14① 投影锁死先例 test_stub_graphs）：
- TravelState 仿 DeepState 建模（输入同构 + 产出预声明）；MainState 增 travel 输入
  投影与产出同名回填键；投影锁死（keys <= set(MainState.__annotations__) 先例形态）；
- GRAPH_REGISTRY 注册 travel 子图（BUILTIN_ROUTING 加 travel 行=层①兜底表）；
  route_by_mode 按 spec.routing ∩ registry 分发（主图拓扑零改动）；
- langgraph.json 第四入口 app.agent.graphs.travel:graph（registry.py:13 口径）；
- 桩轮=「brief 齐备直通形态」（api.md §7.4 :1425——批次 2 桩轮即此形态）：
  stage(intake,done) → stage(orchestrate,running,extra.subagents=[四域]) → 域进度帧
  → stage(orchestrate,done) → stage(conflict,running) → stage(conflict,done,
  extra={"fixed":N}) → stage(write,running,label=装配行程报告) → stage(write,done)；
  travel 轮零 sources/images 帧（结构性抑制）。
桩=确定性假实现零 LLM 零 MCP（真件：intake 批次 2 后半、专家/统筹/冲突批次 4、
双门+端点批次 5）。
"""

import asyncio
import json
from pathlib import Path
from typing import Any

from app.agent.graphs.main import route_by_mode
from app.agent.graphs.registry import BUILTIN_ROUTING, GRAPH_REGISTRY
from app.agent.graphs.travel import graph as travel_graph
from app.agent.state import MainState, TravelState

_TURN_ID = "c31b9d74-0000-4000-8000-000000000002"
_THREAD_ID = "7d2f0a1e-0000-4000-8000-000000000001"

#: TravelState 输入字段（TurnRunner 注入面；与 DeepState 输入同构——R14①）
_TRAVEL_INPUT_KEYS = {
    "turn_id",
    "thread_id",
    "user_id",
    "query",
    "mode",
    "chat_model_key",
    "messages",
    "summary",
    "parent_turn_id",
    "parent_sources",
    "parent_block",
    "images",
    "vision_note",
    "memory_hints",
    "memory_block",
    "memory_inventory_block",
    "memory_inventory_hits",
    "memory_directive",
    "spec",
    "query_lang",
}
#: TravelState 产出键（子图节点更新 → 主图同名回填，TurnRunner 经顶层 updates 消费）
_TRAVEL_OUTPUT_KEYS = {
    "travel_brief",
    "travel_domain_cards",
    "travel_conflicts",
    "travel_fixed",
    "answer_md",
    "errors",
    "degraded",
    "degraded_reason",
}


# ---- ① 状态投影锁死（R14① 形态） ----


def test_travel_state_declares_contract_keys() -> None:
    assert _TRAVEL_INPUT_KEYS <= set(TravelState.__annotations__)
    assert _TRAVEL_OUTPUT_KEYS <= set(TravelState.__annotations__)


def test_travel_state_mode_literal_pinned() -> None:
    assert TravelState.__annotations__["mode"] is not None
    assert getattr(TravelState.__annotations__["mode"], "__args__", None) == ("travel",)


def test_main_state_projects_travel_keys() -> None:
    """MainState 增 travel 输入投影（输入同构）与产出同名回填键（R14①）。"""
    assert _TRAVEL_OUTPUT_KEYS <= set(MainState.__annotations__)


def test_main_graph_channels_include_travel_outputs() -> None:
    keys = {"travel_brief", "travel_domain_cards", "travel_conflicts", "travel_fixed"}
    assert keys <= set(travel_graph.channels)
    assert keys <= set(MainState.__annotations__)


# ---- ② GRAPH_REGISTRY 注册 + route_by_mode 分发（ADR-012 第四例） ----


def test_registry_contains_travel_subgraph() -> None:
    assert "travel" in GRAPH_REGISTRY
    assert GRAPH_REGISTRY["travel"] is travel_graph


def test_builtin_routing_travel_row() -> None:
    """层①兜底表加 travel 行（registry.py BUILTIN_ROUTING 与契约 routing 节恒等）。"""
    assert BUILTIN_ROUTING == {"fast": "fast", "deep": "deep", "travel": "travel"}


def test_route_by_mode_travel_via_spec_routing() -> None:
    spec: dict[str, Any] = {
        "routing": {
            "default_mode": "fast",
            "modes": {"fast": "fast", "deep": "deep", "travel": "travel"},
        }
    }
    assert route_by_mode({"mode": "travel", "spec": spec}) == "travel"


def test_route_by_mode_travel_row_missing_falls_back_to_default() -> None:
    """层②兜底：mode=travel 行缺失 → modes[default_mode] 解析（现状兜底语义零变化）。"""
    spec: dict[str, Any] = {
        "routing": {"default_mode": "fast", "modes": {"fast": "fast", "deep": "deep"}}
    }
    assert route_by_mode({"mode": "travel", "spec": spec}) == "fast"


def test_route_by_mode_layer1_builtin_contains_travel() -> None:
    """层①兜底（routing 整节缺失）→ BUILTIN_ROUTING 含 travel 行路由到 travel 子图。"""
    assert route_by_mode({"mode": "travel", "spec": None}) == "travel"


def test_main_graph_has_travel_node() -> None:
    """主图壳遍历 GRAPH_REGISTRY 挂子图节点——travel 注册即自动挂（build_main_graph
    :140-153 既有口径零改动）；注册后 route targets 自映 travel。"""
    nodes = set(travel_graph.get_graph().nodes)
    assert {
        "travel_intake",
        "travel_orchestrate",
        "conflict_check",
        "conflict_resolve",
        "travel_writer",
    } <= nodes


# ---- ③ langgraph.json 第四入口 ----


def test_langgraph_json_registers_travel_entry() -> None:
    langgraph_json = (
        Path(__file__).resolve().parents[2] / "langgraph.json"
    )
    payload = json.loads(langgraph_json.read_text(encoding="utf-8"))
    assert payload["graphs"]["travel"] == "app.agent.graphs.travel:graph"
    assert set(payload["graphs"]) >= {"main", "fast", "deep", "travel"}


# ---- ④ 直通轮事件序列（api.md §7.4 :1424-1433「brief 齐备直通形态」——批次 2 第二段起
# intake 真件：L0 全命中免 L1 路径零 LLM，序列测试保持确定性） ----


def _stub_state() -> dict[str, Any]:
    return {
        "turn_id": _TURN_ID,
        "thread_id": _THREAD_ID,
        "user_id": USER_ID_ANY,
        # L0 全命中 query（第一档六项齐备——免 L1 路径零 LLM 调用，test_travel_intake_node
        # 同款载体；spec 无 travel.intake 节=节点回落代码内置种子注册表/规则）
        "query": "5月1日到5月3日从上海出发去杭州玩3天，2位大人，预算5000元",
        "mode": "travel",
        "spec": {"travel": {"enabled": True}},
        "query_lang": "zh",
    }


USER_ID_ANY = "00000000-0000-4000-8000-000000000001"


def _collect_custom_events() -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []

    async def _run() -> None:
        async for chunk in travel_graph.astream(_stub_state(), stream_mode="custom"):
            events.append(chunk)

    asyncio.run(_run())
    return events


def _stage_pairs(events: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(str(e.get("stage_key")), str(e.get("status"))) for e in events]


class TestTravelStubSequence:
    def test_stub_stage_sequence_matches_contract(self) -> None:
        """§7.4 直通轮序列：intake done → orchestrate running → 域进度帧 → orchestrate
        done → conflict running → conflict done(fixed) → write running → write done。
        （intake running 归 TurnRunner 图前发布——M2 批次 1 先例，子图内零自发；
        intake done 由真件节点发射——批次 2 第二段，L0 全命中免 L1 零 LLM。）"""
        events = _collect_custom_events()
        assert _stage_pairs(events) == [
            ("intake", "done"),
            ("orchestrate", "running"),
            ("orchestrate", "running"),
            ("orchestrate", "running"),
            ("orchestrate", "running"),
            ("orchestrate", "running"),
            ("orchestrate", "done"),
            ("conflict", "running"),
            ("conflict", "done"),
            ("write", "running"),
            ("write", "done"),
        ]

    def test_orchestrate_subagents_four_domains(self) -> None:
        """stage(orchestrate,running,extra.subagents=[transport,hotel,attraction,dining])
        ——deep 的自由文本子课题与 travel 的封闭域值共用条目形状（api.md §7.2 :981）。"""
        events = _collect_custom_events()
        running = [e for e in events if e.get("stage_key") == "orchestrate" and e.get("status") == "running"]
        first = running[0]
        domains = [entry["subtopic"] for entry in first["extra"]["subagents"]]
        assert domains == ["transport", "hotel", "attraction", "dining"]
        # 域进度帧逐域就地更新：末帧四域全部 done（桩=确定性零失败）
        last_progress = running[-1]
        assert [entry["status"] for entry in last_progress["extra"]["subagents"]] == ["done"] * 4

    def test_conflict_done_carries_fixed_zero(self) -> None:
        """stage(conflict,done,extra={"fixed":N})——桩零冲突 fixed=0（§7.4 冻结例形态；
        真实 conflict_resolve 回路发射面归批次 4）。"""
        events = _collect_custom_events()
        conflict_done = [
            e for e in events if e.get("stage_key") == "conflict" and e.get("status") == "done"
        ]
        assert conflict_done and conflict_done[0]["extra"] == {"fixed": 0}

    def test_writer_label_pinned(self) -> None:
        """stage(write,running,label=装配行程报告)——travel_writer 复用既有 write，
        label 区分（api.md §7.2 :973）。"""
        events = _collect_custom_events()
        write_running = [
            e for e in events if e.get("stage_key") == "write" and e.get("status") == "running"
        ]
        assert write_running and write_running[0].get("label") == "装配行程报告"

    def test_no_sources_or_images_frames(self) -> None:
        """travel 轮零 sources/images 帧（api.md §7.4 :1444 结构性抑制）。"""
        events = _collect_custom_events()
        assert all(e.get("type") not in {"sources", "images"} for e in events)

    def test_final_state_outputs(self) -> None:
        """直通轮终态：answer_md 非空 + travel 四产出键齐备 + intake 真件 brief 形态
        （complete=True/l0_only=True——第一档全命中；TurnRunner 落库消费面）。"""

        async def _run() -> dict[str, Any]:
            return await travel_graph.ainvoke(_stub_state())

        final = asyncio.run(_run())
        assert isinstance(final.get("answer_md"), str) and final["answer_md"].strip()
        assert final.get("travel_fixed") == 0
        assert final.get("travel_conflicts") == []
        assert isinstance(final.get("travel_domain_cards"), list)
        brief = final.get("travel_brief", {})
        assert brief.get("complete") is True
        assert brief.get("l0_only") is True  # 免 L1（零 LLM 调用路径）
        assert brief.get("fields", {}).get("destination", {}).get("value") == "杭州"
