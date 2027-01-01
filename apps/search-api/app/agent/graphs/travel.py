"""travel 模式子图（travel 批次 4 全真件接线 + 批次 5 双门——REQ-079/M8/ADR-026）。

拓扑（api.md §7.4 travel 序列 v1.66/v1.67 对应形态；批次 5 钉定书 §三 A1）：

    START →（route_by_travel_resume 条件入口——先例 kb_gate.route_by_approval）
      ｜ 无恢复键 → travel_intake（真件，`nodes/travel_intake.py`）
      ｜ intake_resume 在场 → travel_intake（复检——过门/再挂/超时兜底收尾三臂）
      ｜ approval_choice∈{approve,adjust} → **直达 travel_writer**（立项 §3.6 拓扑行
        「批准/改判→resume→travel_writer」——跳过 orchestrate/conflict）
    travel_intake →（route_after_intake 三叉：non_travel/wrapup→END｜缺项挂点→
      intake_wait｜过门→travel_orchestrate）
    travel_orchestrate → conflict_check → conflict_resolve
      →（route_after_conflict 三叉：round<3 ∧ fixable 未解 hard 回路 conflict_check
        ｜未解 hard〔round≥3 或仅 non-fixable〕→ trip_approval_wait 挂点
        ｜else → travel_writer）→ END

**两空操作终结节点**（批次 5——先例 kb_gate approval_wait:1258）：`intake_wait`/
`trip_approval_wait` 只为让图自然 END——TurnRunner 消费终态流、落 awaiting_approval
（载体=turn_intakes/turn_approvals 行）后协程释放（两阶段执行，ADR-019 同构）。

**五节点全真件**（批次 4 真件接线替换批次 2 桩——§十.2 行为切换点）：
- `travel_orchestrate`（`nodes/travel_orchestrate.py`）：create_deep_agent 统筹装配
  （FS 收窄 {task, read_file} + 四专家 SubAgent + 双闸）——关闸/无执行面=批次 2
  直通退化形态（G3：`test_travel_stub_graphs` 零改动保持绿的承载面）；批次 5
  OQ-16 读侧注入分区（在档域零重派、缺失域重派）；
- `conflict_check`/`conflict_resolve`（`nodes/travel_conflict.py`）：11 条确定性规则
  引擎 + 修复动作 map（零 LLM——无执行面依赖，plan 缺席=零冲突降级直通）；
  批次 5 trip_approval 挂门载荷组装（resolve 内）；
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
    （non_travel 轮止于 stage(intake,done)——守门直答，后段结构性不出现；
    intake 挂起/复检轮帧形态：首趟 done→挂点 END；复检趟节点自持 running/done
    配对——TurnRunner 恢复路径不发首 stage）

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

#: trip_approval 门 resume 放行臂值域（cancel 不恢复——裁决收口终态由 service 承担）
_RESUME_DIRECT_TO_WRITER_CHOICES = ("approve", "adjust")


def route_by_travel_resume(state: Any) -> str:
    """START 条件入口（批次 5 钉定书 §三 A1——先例 kb_gate.route_by_approval:1204）：

    - 无恢复键（阶段 1 常规入图）→ ``travel_intake``（现状逐字节 G3）；
    - ``intake_resume`` 在场 → ``travel_intake``（复检——submit 复检/超时兜底/
      regenerate 重规划三源共用）；
    - ``approval_choice∈{approve,adjust}`` → **直达 ``travel_writer``**（立项 §3.6
      拓扑行「批准/改判→resume→travel_writer」——跳过 orchestrate/conflict；重建链
      由 TurnRunner resume 注入 travel_domain_cards/travel_plan）。
    ``approval_choice="cancel"`` 不恢复（轮终态 canceled 收口由 service 裁决面承担）。
    """
    resume = state.get("intake_resume")
    if isinstance(resume, dict) and resume:
        return "travel_intake"
    choice = str(state.get("approval_choice") or "")
    if choice in _RESUME_DIRECT_TO_WRITER_CHOICES:
        return "travel_writer"
    return "travel_intake"


def intake_wait(state: Any, config: RunnableConfig | None = None) -> dict[str, Any]:
    """intake 门空操作终结节点（批次 5——先例 kb_gate.approval_wait 形态）：
    只为让图自然 END——TurnRunner 落 awaiting_approval（载体=turn_intakes 行）+
    发布 intake_requested 后协程释放（两阶段执行）。同步零操作（零 IO 零 state
    更新）。"""
    return {}


def trip_approval_wait(state: Any, config: RunnableConfig | None = None) -> dict[str, Any]:
    """trip_approval 门空操作终结节点（批次 5——先例 approval_wait 形态）：
    TurnRunner 落 awaiting_approval（载体=turn_approvals 行，gate_payload=
    {schema_version:2, kind:"trip_approval", …}）+ 发布 approval_requested 后协程
    释放。同步零操作。"""
    return {}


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
    """编译 travel 子图（五真件节点 + 两空操作终结 + 三条件边——批次 5 双门）：
    intake 出三叉（orchestrate/intake_wait/END）、conflict_resolve 出三叉
    （conflict_check 回路/trip_approval_wait 挂点/travel_writer）、START 条件入口
    （intake 复检｜approve/adjust 直达 writer｜常规 intake）。"""
    builder = StateGraph(TravelState)
    builder.add_node("travel_intake", travel_intake)
    builder.add_node("travel_orchestrate", travel_orchestrate)
    builder.add_node("conflict_check", _conflict_check_entry)
    builder.add_node("conflict_resolve", _conflict_resolve_entry)
    builder.add_node("travel_writer", travel_writer)
    builder.add_node("intake_wait", intake_wait)
    builder.add_node("trip_approval_wait", trip_approval_wait)
    builder.add_conditional_edges(
        START,
        route_by_travel_resume,
        ["travel_intake", "travel_writer"],
    )
    # 批次 5 三叉（A1）：non_travel/wrapup→END｜缺项挂点→intake_wait｜过门→orchestrate
    builder.add_conditional_edges(
        "travel_intake",
        route_after_intake,
        ["travel_orchestrate", "intake_wait", END],
    )
    builder.add_edge("travel_orchestrate", "conflict_check")
    builder.add_edge("conflict_check", "conflict_resolve")
    # 批次 5 三叉（A1）：回路（既有判据不动）｜未解 hard→trip_approval_wait｜writer
    builder.add_conditional_edges(
        "conflict_resolve",
        route_after_conflict,
        ["conflict_check", "trip_approval_wait", "travel_writer"],
    )
    builder.add_edge("intake_wait", END)
    builder.add_edge("trip_approval_wait", END)
    builder.add_edge("travel_writer", END)
    return builder.compile()


graph = build_travel_graph()
