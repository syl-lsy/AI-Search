"""integration 层：travel 冲突回路真编译图级覆盖（B4-12 评审遗留清偿；批次 5 挂点臂适配）。

覆盖点（unit ``test_travel_conflict_engine._drive_loop`` 手工按拓扑驱动不经过真图边与
state 合流，集成既有夹具 plan 缺 days 恒零冲突 route 恒直出 writer——本文件补真图面）：
- conflict_resolve → conflict_check back-edge（graph.add_conditional_edges 路径映射）在
  **真编译 travel 子图**上真实走通：跨节点 ``travel_conflict_round`` 累计经真 LangGraph
  state 合流（round 1→2→3）；
- ≤3 轮终止性：round 达 ``CONFLICT_LOOP_MAX``(=3，与 graphs/travel.py 回路帽同值常量)
  即出回路——**批次 5 挂点臂**（route_after_conflict 三叉：未解 hard→trip_approval_wait，
  钉定书 §三 A1/A3——批次 4「帽值出回路进 writer 出票带标注」形态退役）；
- fixable 清零：首轮可修 hard 冲突（r3 超密度）修复后次轮复检无 hard fixable → 出回路
  进 travel_writer（零 hard 臂不变）。

入口形态（绕过 intake/orchestrate）：手工构造**含 days 的 TripPlan fixture**，以
checkpointer + ``aupdate_state(state, as_node="travel_orchestrate")`` 把状态定位在
travel_orchestrate→conflict_check 边上，再 ``astream(None)`` 从 conflict_check 续跑——
节点/条件边/state 合流全部走真编译图（``travel_graph.builder.compile(
checkpointer=MemorySaver())`` 同拓扑重编译，仅差 checkpointer）；node 序列断言
``travel_intake``/``travel_orchestrate`` 缺席证绕过。

假体先例沿 test_travel_real_chain_round.py：writer LLM 面（流式假模型）与 artifact
登记面经 monkeypatch 注入，零物理外呼；冲突引擎=确定性零 LLM 真件直跑。
"""

from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver

from app.agent.graphs.travel import graph as travel_graph
from app.agent.nodes import travel_writer as writer_module
from app.agent.nodes.travel_conflict import CONFLICT_LOOP_MAX
from app.agent.tools.registry import SearchChain
from app.agent.travel_middleware import ToolCallRecorder

TURN_ID = "c31b9d74-0000-4000-8000-00000000000a"
THREAD_ID = "7d2f0a1e-0000-4000-8000-00000000000b"
USER_ID = "00000000-0000-4000-8000-000000000001"

_QUERY = "5月1日到5月3日从上海出发去杭州玩3天，2位大人，预算5000元"

_BBOX = {"sw": {"lng": 119.9, "lat": 30.0}, "ne": {"lng": 120.5, "lat": 30.6}}


# ── 行程 fixture 构造（含 days——绕过 orchestrate 的手工 TripPlan）──


def _coord(lng: float = 120.15, lat: float = 30.28) -> dict[str, float]:
    return {"lng": lng, "lat": lat}


def _slot(
    name: str,
    time: str,
    *,
    duration_min: int = 60,
    buffer_min: int = 15,
    lng: float = 120.15,
    lat: float = 30.28,
    period: str = "morning",
) -> dict[str, Any]:
    return {
        "period": period,
        "name": name,
        "time": time,
        "coord": _coord(lng, lat),
        "buffer_min": buffer_min,
        "duration_min": duration_min,
        "research_links": [],
    }


def _day(date: str, slots: list[dict[str, Any]], **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "date": date,
        "weekday": "",
        "archetype": "city",
        "lead_anchor": slots[0]["name"] if slots else "",
        "slots": slots,
        "attractions": [],
        "dining": [],
        "specialties": [],
    }
    base.update(overrides)
    return base


def _plan(days: list[dict[str, Any]], **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "title": "杭州三日",
        "start_date": "2027-01-01",
        "end_date": "2027-01-03",
        "destination": {"name": "杭州", "bbox": _BBOX},
        "pace": "standard",
        "party": {"adults": 2, "children": []},
        "days": days,
    }
    base.update(overrides)
    return base


def _unresolvable_r7_plan() -> dict[str, Any]:
    """永远无法自动修复的 fixable hard 冲突 fixture：r7 预订截止早于出行日，且
    backups[] 为空（conflict_resolve 无法换替补 → fixed 恒 0 → 轮次持续到帽值）。"""
    attraction = {
        "name": "灵隐寺",
        "city": "杭州",
        "coord": _coord(120.10, 30.24),
        "booking": {"status": "可订", "must_book_by": "2026-12-25"},
    }
    days = [_day("2027-01-02", [_slot("灵隐寺", "09:30", lng=120.10)], attractions=["灵隐寺"])]
    return _plan(days, attractions=[attraction])


def _fixable_r3_plan() -> dict[str, Any]:
    """首轮可自动修复的 fixable hard 冲突 fixture：r3 leisure 密度（4 slots > 3），
    conflict_resolve 删减 1 slot → 次轮复检硬冲突清零。"""
    coords = [120.15, 120.16, 120.17, 120.18]
    slots = [_slot(f"景点{i}", f"{9 + i * 2:02d}:00", lng=coords[i]) for i in range(4)]
    return _plan([_day("2027-01-01", slots)], pace="leisurely")


# ── 假体环境（沿 test_travel_real_chain_round 先例：writer LLM / artifact 登记）──


class _FakeWriterModel:
    """假流式 writer：astream 产 markdown 答案，记录 prompt 供状态合流断言。"""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def astream(self, prompt_text: str, config: Any = None, **kwargs: Any):
        self.prompts.append(prompt_text)
        for chunk in (
            "# 杭州 行程规划\n\n",
            "## 交通\n\n| 车次 | 出发 | 到达 |\n| --- | --- | --- |\n"
            "| G7301 | 上海虹桥 | 杭州东 |\n",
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


@pytest.fixture
def fake_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> dict[str, Any]:
    writer_model = _FakeWriterModel()
    monkeypatch.setattr(writer_module, "build_chat_model", lambda alias, **kw: writer_model)
    monkeypatch.setattr(writer_module, "register_code_artifacts", _FakeRegister())
    monkeypatch.setattr(writer_module.sandbox_settings, "artifacts_dir", str(tmp_path))
    return {"writer_model": writer_model, "tmp_path": tmp_path}


def _travel_state(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "turn_id": TURN_ID,
        "thread_id": THREAD_ID,
        "user_id": USER_ID,
        "query": _QUERY,
        "mode": "travel",
        "spec": {"travel": {"enabled": True}},
        "query_lang": "zh",
        "travel_brief": {},
        "travel_plan": plan,
    }


def _configurable() -> dict[str, Any]:
    return {
        "search_chain": SearchChain(
            sources=["tavily"], backup=None, degraded=False, detail="tavily"
        ),
        "session_factory": object(),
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


async def _drive_from_conflict_check(state: dict[str, Any]) -> dict[str, Any]:
    """真编译 travel 子图 + checkpointer：update_state 定位到 travel_orchestrate
    出边 → 从 conflict_check 续跑并收集逐节点 updates 与 custom 事件。"""
    graph = travel_graph.builder.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": THREAD_ID, **_configurable()}}
    await graph.aupdate_state(config, state, as_node="travel_orchestrate")
    entry_snapshot = await graph.aget_state(config)
    node_seq: list[str] = []
    updates: dict[str, list[dict[str, Any]]] = {}
    events: list[dict[str, Any]] = []
    async for mode, payload in graph.astream(
        None, config=config, stream_mode=["custom", "updates"]
    ):
        if mode == "custom":
            events.append(payload if isinstance(payload, dict) else {"raw": payload})
        elif isinstance(payload, dict):
            for node, update in payload.items():
                node_seq.append(str(node))
                if isinstance(update, dict):
                    updates.setdefault(str(node), []).append(update)
    final_snapshot = await graph.aget_state(config)
    return {
        "next_after_entry": tuple(entry_snapshot.next),
        "node_seq": node_seq,
        "updates": updates,
        "events": events,
        "final_state": dict(final_snapshot.values),
    }


# ── ① back-edge 真实走通 + round 累计经真 LangGraph state 合流 ──


async def test_conflict_resolve_back_edge_traverses_real_graph_and_accumulates_round(
    fake_env: dict[str, Any],
) -> None:
    """不可自动修复的 fixable hard 冲突（r7，无 backup）驱动真图：resolve → check
    back-edge 真实往返，round 经真 state 合流递增 1→2→3（非手工拓扑驱动）。"""
    result = await _drive_from_conflict_check(_travel_state(_unresolvable_r7_plan()))

    # 入口绕过：update_state as_node=travel_orchestrate 后 next 直指 conflict_check，
    # 真图 node 序列不含 travel_intake/travel_orchestrate
    assert result["next_after_entry"] == ("conflict_check",)
    node_seq = result["node_seq"]
    assert "travel_intake" not in node_seq
    assert "travel_orchestrate" not in node_seq
    assert node_seq[0] == "conflict_check"

    # back-edge 真实往返：每次 resolve 后条件边映射回 conflict_check（三轮交替）
    assert node_seq[:6] == ["conflict_check", "conflict_resolve"] * 3

    # 跨节点 state 合流：conflict_check 入口 +=1 逐轮回写，累计 1→2→3
    checks = result["updates"]["conflict_check"]
    resolves = result["updates"]["conflict_resolve"]
    assert [u["travel_conflict_round"] for u in checks] == [1, 2, 3]
    assert len(resolves) == 3
    assert [u["travel_fixed"] for u in resolves] == [0, 0, 0]

    # 冲突载荷每轮稳定为 r7 hard fixable（无 backup → fixed 恒 0，回路持续）
    for check in checks:
        findings = check["travel_conflicts"]
        assert [f["rule_id"] for f in findings] == ["r7"]
        assert findings[0]["severity"] == "hard"
        assert findings[0]["fixable"] is True

    # 终态 round 经 state 合流保留（未被跨轮回边重置）
    assert result["final_state"]["travel_conflict_round"] == 3


# ── ② ≤3 轮终止性（round 达 CONFLICT_LOOP_MAX 即出——批次 5 挂点臂）──


async def test_conflict_loop_caps_at_loop_max_and_exits_to_gate(
    fake_env: dict[str, Any],
) -> None:
    """不可自动修复冲突：conflict_check 恰被调度 CONFLICT_LOOP_MAX(=3) 次后出回路
    进 **trip_approval_wait 挂点**（批次 5 A1 三叉——批次 4「帽值出回路进 writer
    出票带标注」形态随挂点启用退役，hard 不再直通 writer）；stage 面冲突三轮
    running/done，write 段结构性不出现；挂门载荷组装进 state（TurnRunner 消费面）。"""
    assert CONFLICT_LOOP_MAX == 3  # 钉值（与 graphs/travel.py 回路帽同值常量）

    result = await _drive_from_conflict_check(_travel_state(_unresolvable_r7_plan()))
    node_seq = result["node_seq"]

    assert node_seq.count("conflict_check") == CONFLICT_LOOP_MAX
    assert node_seq.count("conflict_resolve") == CONFLICT_LOOP_MAX
    assert node_seq == ["conflict_check", "conflict_resolve"] * CONFLICT_LOOP_MAX + [
        "trip_approval_wait"
    ]
    assert result["final_state"]["travel_conflict_round"] == CONFLICT_LOOP_MAX
    assert "travel_writer" not in node_seq

    conflict_done = [
        e
        for e in result["events"]
        if e.get("stage_key") == "conflict" and e.get("status") == "done"
    ]
    assert [e.get("extra") for e in conflict_done] == [
        {"fixed": 0}
    ] * CONFLICT_LOOP_MAX
    # write 段结构性不出现（挂点退役——零出票零 artifact；键可省=writer 未跑）
    assert not [
        e for e in result["events"] if e.get("stage_key") == "write"
    ]
    assert not result["final_state"].get("travel_artifacts")

    # 挂门载荷（A3——TurnRunner open_approval 写入源）：v2+kind+conflicts（r7）
    payload = result["final_state"]["trip_gate_payload"]
    assert payload["schema_version"] == 2
    assert payload["kind"] == "trip_approval"
    assert payload["conflicts"][0]["rule_id"] == "r7"
    assert result["final_state"]["trip_gate_verdict"] == "conflict"


# ── ③ fixable 清零 → 出回路进 writer（非靠帽值退出）──


async def test_fixable_conflict_fixed_exits_loop_to_writer(fake_env: dict[str, Any]) -> None:
    """首轮可修冲突（r3 超密度）：resolve 修复 fixed=1 → back-edge 复检次轮 hard
    fixable 清零 → 出回路进 writer（2 轮 < 帽值 3）；修复后 plan 经真 state 合流
    进次轮复检与 writer 提示词（3 slots）。"""
    result = await _drive_from_conflict_check(_travel_state(_fixable_r3_plan()))
    node_seq = result["node_seq"]
    checks = result["updates"]["conflict_check"]
    resolves = result["updates"]["conflict_resolve"]

    assert [u["travel_conflict_round"] for u in checks] == [1, 2]
    assert [u["travel_fixed"] for u in resolves] == [1, 0]
    assert len(checks) < CONFLICT_LOOP_MAX  # 非帽值退出：fixable 清零主动出回路

    # 首轮检出 r3 hard fixable；次轮复检 hard fixable 清零
    r3_findings = [f for f in checks[0]["travel_conflicts"] if f["rule_id"] == "r3"]
    assert len(r3_findings) == 1
    assert r3_findings[0]["severity"] == "hard"
    assert r3_findings[0]["fixable"] is True
    second_hard_fixable = [
        f
        for f in checks[1]["travel_conflicts"]
        if f["severity"] == "hard" and f["fixable"] is True
    ]
    assert second_hard_fixable == []

    # 真图节点序列：两轮后直出 writer
    assert node_seq == [
        "conflict_check",
        "conflict_resolve",
        "conflict_check",
        "conflict_resolve",
        "travel_writer",
    ]

    # 修复后 plan（删减 1 slot）经真 state 合流：次轮复检与 writer 消费同一新 plan
    final_plan = result["final_state"]["travel_plan"]
    assert [s["name"] for s in final_plan["days"][0]["slots"]] == ["景点0", "景点1", "景点2"]
    prompt = fake_env["writer_model"].prompts[0]
    assert "景点2" in prompt and "景点3" not in prompt
    assert result["final_state"]["travel_conflict_round"] == 2

    conflict_done = [
        e
        for e in result["events"]
        if e.get("stage_key") == "conflict" and e.get("status") == "done"
    ]
    assert [e.get("extra") for e in conflict_done] == [{"fixed": 1}, {"fixed": 0}]
