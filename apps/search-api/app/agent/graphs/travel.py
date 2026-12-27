"""travel 模式子图（travel 批次 2——骨架 + intake 真件 + 四桩节点，REQ-079/M8/ADR-026）。

拓扑（api.md §7.4 travel 序列 v1.66/v1.67 对应的批次 2 形态）：

    START → travel_intake（真件，`nodes/travel_intake.py`）
          →（non_travel 直达 END〔PRD A67 末条——不进规划管道〕｜travel_orchestrate）
          → conflict_check → conflict_resolve
          →（travel_fixed>0 回路 conflict_check〔≤3 轮——批次 4 真件〕｜travel_writer）→ END

**intake 真件**（批次 2 第二段，PRD A66）：L0 确定性抽取（spec.travel.intake.rules
四组件零 LLM 先行，L0 全命中第一档→免 L1）→ L1 `travel.intake.parse` 结构化解析
（intent 四态 + 逐字段 confidence）→ L2 灰区判定（confidence_floor=0.70 缺项出
missing_fields）；批次 2 直通形态=缺项不挂起（挂起门归批次 5），non_travel 守门
直达 END（守门文案经 answer_md 走 completed 终态）。
**其余四节点=确定性桩**（零 LLM 零 MCP）：travel_orchestrate 桩=四域进度帧确定性
推进（专家真件批次 4）；conflict_check 桩=零冲突（冲突引擎九规则真件批次 4）；
conflict_resolve 桩=零修复（extra.fixed 恒 0——发射形态按 §7.4 冻结例，回路计数
真件批次 4）；travel_writer 桩=确定性占位报告（真 writer 批次 4）。真件实装时逐
节点迁入 `app/agent/nodes/travel_*.py`（deep.py 节点文件先例），本文件保留图装配
与 module 级 `graph`。

发射的 custom 信号序列对齐 api.md §7.4 travel 主干现行子集（intake running 归
TurnRunner 图前发布——M2 批次 1 plan 先例，图内不自发 running 避免重复 seq）：

    stage(intake,done)
    → stage(orchestrate,running,extra.subagents=[四域 running])
      → 域进度帧（同 key 多次出现、extra.subagents 条目逐域就地更新）
      → stage(orchestrate,done)
    → stage(conflict,running) → stage(conflict,done,extra={"fixed":0})
    → stage(write,running,label=装配行程报告) → stage(write,done)
    （non_travel 轮止于 stage(intake,done)——守门直答，后段结构性不出现）

travel 轮零 sources/images 帧（api.md §7.4 :1444 结构性抑制——来源经 TripPlan
artifacts 通道，批次 4 落地）；done 由 TurnRunner 落库终态后自发布（图不发 done）。
G3：`spec.travel.enabled` 缺省 false——关闸期 mode=travel 建轮 400001（api.md
§2.1），travel 子图注册不改变任何存量行为（route_by_mode 仅在 routing 含 travel 行
∧ mode=travel 时进入本图，而该形态轮在关闸期不存在）。
"""

from typing import Any

from langgraph.graph import END, START, StateGraph

from app.agent.graphs.signals import emit_stage
from app.agent.nodes.travel_intake import route_after_intake, travel_intake
from app.agent.state import TravelState

#: 四专家域（api.md §7.2 :981——`extra.subagents[]` travel 域值，封闭枚举）
_TRAVEL_DOMAINS: tuple[str, ...] = ("transport", "hotel", "attraction", "dining")

#: conflict_resolve 回路帽（nacos-config.md §3 v1.77 orchestrate/冲突回路 ≤3——
#: 批次 4 真件消费；桩恒一次通过不触达）
_CONFLICT_LOOP_MAX = 3

#: 桩轮占位报告（确定性——零 LLM；真 writer 批次 4 替换）
_STUB_ANSWER_MD_TEMPLATE = (
    "# 行程规划（批次 2 桩轮）\n\n"
    "> 本轮为 travel 子图批次 2 桩轮输出（确定性占位，零 LLM/零外部数据源）——"
    "travel 专家与冲突引擎真件归批次 4，行程内容暂不可用作决策依据。\n\n"
    "- 目的地意图：{query}\n"
    "- 交通 / 住宿 / 景点 / 餐饮四域卡片：桩占位"
    "（stage(orchestrate) 四域进度帧同源）\n"
    "- 冲突校验：零冲突（stage(conflict,done).extra.fixed=0 同源）\n"
)


def travel_orchestrate(state: TravelState) -> dict[str, Any]:
    """travel_orchestrate 桩：四域进度帧确定性推进（零 LLM 零 MCP 零外部调用）。

    帧形态对齐 api.md §7.2 :981——`extra.subagents[]` 条目形状与 deep 共用
    （subtopic 域值=四封闭域）；专家真件（orchestrator+四域专家）批次 4 实装。
    """
    entries = [{"subtopic": domain, "status": "running"} for domain in _TRAVEL_DOMAINS]
    emit_stage(
        "orchestrate",
        "running",
        extra={"subagents": [dict(entry) for entry in entries]},
    )
    for done_count in range(1, len(_TRAVEL_DOMAINS) + 1):
        for index in range(done_count):
            entries[index]["status"] = "done"
        emit_stage(
            "orchestrate",
            "running",
            extra={"subagents": [dict(entry) for entry in entries]},
        )
    emit_stage("orchestrate", "done")
    return {
        "travel_domain_cards": [
            {"domain": domain, "status": "done", "stub": True}
            for domain in _TRAVEL_DOMAINS
        ]
    }


def conflict_check(state: TravelState) -> dict[str, Any]:
    """conflict_check 桩：零冲突直通（九规则引擎真件批次 4；trip_approval 硬冲突门
    第二挂起点随批次 5 双门实装）。"""
    emit_stage("conflict", "running")
    return {"travel_conflicts": []}


def conflict_resolve(state: TravelState) -> dict[str, Any]:
    """conflict_resolve 桩：零修复（extra.fixed 恒 0——§7.4 冻结例发射形态；
    auto-fix 回路计数真件批次 4，`stage(conflict,done).extra.fixed` 镜像已随
    api.d.ts StageExtra.fixed 落型）。"""
    fixed = 0
    emit_stage("conflict", "done", extra={"fixed": fixed})
    return {"travel_fixed": fixed}


def route_after_conflict(state: TravelState) -> str:
    """conflict_resolve 出条件边：有未解冲突回 conflict_check（≤3 轮回路——批次 4
    真件判据），零冲突/已解进 travel_writer。桩恒走 writer（fixed=0）。"""
    fixed = int(state.get("travel_fixed") or 0)
    if fixed > 0:
        return "conflict_check"
    return "travel_writer"


def travel_writer(state: TravelState) -> dict[str, Any]:
    """travel_writer 桩：确定性占位报告经 answer_md 回填（TurnRunner 终态落库统一
    读该键——DeepState answer_md 先例）；真 writer 批次 4 实装（TripPlan 经
    artifacts 通道承载，本桩零 artifacts 产出——artifact_type=trip 归批次 4）。"""
    emit_stage("write", "running", label="装配行程报告")
    query = str(state.get("query") or "")
    answer_md = _STUB_ANSWER_MD_TEMPLATE.format(query=query)
    emit_stage("write", "done")
    return {"answer_md": answer_md}


def build_travel_graph() -> Any:
    """编译 travel 子图（五桩节点 + conflict_resolve 条件边——回路结构预置、桩恒
    走 writer 出路）。"""
    builder = StateGraph(TravelState)
    builder.add_node("travel_intake", travel_intake)
    builder.add_node("travel_orchestrate", travel_orchestrate)
    builder.add_node("conflict_check", conflict_check)
    builder.add_node("conflict_resolve", conflict_resolve)
    builder.add_node("travel_writer", travel_writer)
    builder.add_edge(START, "travel_intake")
    # 批次 2 第二段（PRD A67 末条）：intake 出条件边——non_travel 直达 END（不进
    # 规划管道，守门文案经 answer_md 走 completed 终态），其余进 orchestrate；
    # 批次 2 直通形态含缺项轮（挂起门归批次 5，complete 仅快照标注）
    builder.add_conditional_edges(
        "travel_intake", route_after_intake, ["travel_orchestrate", END]
    )
    builder.add_edge("travel_orchestrate", "conflict_check")
    builder.add_edge("conflict_check", "conflict_resolve")
    builder.add_conditional_edges(
        "conflict_resolve", route_after_conflict, ["conflict_check", "travel_writer"]
    )
    builder.add_edge("travel_writer", END)
    return builder.compile()


graph = build_travel_graph()
