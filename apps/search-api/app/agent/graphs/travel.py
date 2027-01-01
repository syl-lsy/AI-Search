"""travel 模式子图（travel 批次 4——全真件接线，REQ-079/M8/ADR-026）。

拓扑（api.md §7.4 travel 序列 v1.66/v1.67 对应形态）：

    START → travel_intake（真件，`nodes/travel_intake.py`）
          →（non_travel 直达 END〔PRD A67 末条——不进规划管道〕｜travel_orchestrate）
          → conflict_check → conflict_resolve
          →（travel_conflict_round<3 ∧ 存在 fixable 未解 hard 冲突 回路 conflict_check
            ｜travel_writer）→ END

**五节点全真件**（批次 4 真件接线替换批次 2 桩——§十.2 行为切换点）：
- `travel_orchestrate`（`nodes/travel_orchestrate.py`）：create_deep_agent 统筹装配
  （FS 收窄 {task, read_file} + 四专家 SubAgent + 双闸）——关闸/无执行面=批次 2
  直通退化形态（G3：`test_travel_stub_graphs` 零改动保持绿的承载面）；
- `conflict_check`/`conflict_resolve`（`nodes/travel_conflict.py`）：11 条确定性规则
  引擎 + 修复动作 map（零 LLM——无执行面依赖，plan 缺席=零冲突降级直通；
  ``route_after_conflict`` 判据=round<CONFLICT_LOOP_MAX ∧ fixable 未解 hard）；
- `travel_writer`（`nodes/travel_writer.py`）：TripPlan→markdown 表格答案流式出票
  （引用 [n]↔dataSources 对账 + 16000 硬帽 + 兜底渲染 + trip artifact 登记）——
  关闸/无执行面=批次 2 桩退化形态。

真件轮可测缝（批次 2 既有口径）：configurable 注入 SearchChain 执行面即真件路
（integration 假体轮同缝），缺省 direct ainvoke=直通退化形态，关闸期零外部行为
差异（§十.2）；批次 2 桩体逐字节迁移为退化路径（orchestrate/writer 节点内）。

发射的 custom 信号序列对齐 api.md §7.4 travel 主干现行子集（intake running 归
TurnRunner 图前发布——M2 批次 1 plan 先例，图内不自发 running 避免重复 seq）：

    stage(intake,done)
    → stage(orchestrate,running,extra.subagents=[四域])（真件路含逐域进度帧）
      → stage(orchestrate,done)
    → stage(conflict,running) → stage(conflict,done,extra={"fixed":N})
    → stage(write,running,label=装配行程报告) → stage(write,done)
    （non_travel 轮止于 stage(intake,done)——守门直答，后段结构性不出现）

travel 轮零 sources/images 帧（api.md §7.4 :1444 结构性抑制——来源经 TripPlan
artifacts 通道）；done 由 TurnRunner 落库终态后自发布（图不发 done）。
G3：`spec.travel.enabled` 缺省 false——关闸期 mode=travel 建轮 400001（api.md
§2.1），travel 子图注册不改变任何存量行为（route_by_mode 仅在 routing 含 travel 行
∧ mode=travel 时进入本图，而该形态轮在关闸期不存在）。
"""

from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from app.agent.nodes.travel_conflict import (
    conflict_check_node,
    conflict_resolve as _engine_conflict_resolve,
    route_after_conflict,
)
from app.agent.nodes.travel_intake import route_after_intake, travel_intake
from app.agent.nodes.travel_orchestrate import travel_orchestrate
from app.agent.nodes.travel_writer import travel_writer
from app.agent.state import TravelState


async def _conflict_check_entry(
    state: TravelState, config: RunnableConfig | None = None
) -> dict[str, Any]:
    """conflict_check 图装配入口（引擎节点工厂 TravelState 签名包装——add_node
    StateNode 类型面；r4 route_time_resolver=生产缺省适配器）。"""
    return await conflict_check_node()(state, config)


def _conflict_resolve_entry(
    state: TravelState, config: RunnableConfig | None = None
) -> dict[str, Any]:
    """conflict_resolve 图装配入口（引擎节点 TravelState 签名包装）。"""
    return _engine_conflict_resolve(state, config)


def build_travel_graph() -> Any:
    """编译 travel 子图（五真件节点 + conflict_resolve 条件边——回路判据
    round<CONFLICT_LOOP_MAX ∧ 存在 fixable 未解 hard 冲突，≤3 轮上限）。"""
    builder = StateGraph(TravelState)
    builder.add_node("travel_intake", travel_intake)
    builder.add_node("travel_orchestrate", travel_orchestrate)
    builder.add_node("conflict_check", _conflict_check_entry)
    builder.add_node("conflict_resolve", _conflict_resolve_entry)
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
