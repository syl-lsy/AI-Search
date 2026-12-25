"""deep 模式子图（M2 批次 4：ARCH §4.2 全拓扑接真——writer/finalize/degraded_writer
实装收口；M4 批次 1 段 2：guards 出口第三分支 code_exec 可选节点 REQ-023）。

正常路径 planner → research → reflect ⇄（supplement → reflect 回路）→ guards →
[code_exec（双开关门三条件相与可选段，缺省直达 writer）] → writer → finalize →
END；降级路径 guards -.-> degraded_writer → END（stage_key 见 api.md §7.2）。
planner 为真节点（强模型结构化输出，`nodes/deep_planner.py`——子课题拆分 + 报告大纲 +
顺带分类，history 指代消解，兜底单子课题不终止）；research 为真节点（deepagents 首次
接入，`nodes/deep_research.py`——create_deep_agent 装配子代理并行研究，OQ-33 装配形态 /
OQ-34 Standard 档裁决，搜索/读取阶段与 sources 批次事件）；reflect 为真节点（批次 3，
`nodes/deep_reflect.py`——对照大纲找缺口，结构化 {sufficient, gaps}，修复回喂 →
兜底 sufficient，回路判据 `route_reflect` 单一事实源）；supplement 为真节点（批次 3，
`nodes/deep_supplement.py`——gaps 定向补搜 + 三维去重 + sources 增量批次 ref_no 续编 +
reflect_round 递增方【回路有界性】）；guards 为真节点（批次 3，`nodes/deep_guards.py`
——取消感知/硬超时/预算三检查点，writer 前最后防线：trip → degraded_reason(timeout|
budget) 置位 + TurnRunner 分流 done(degraded) 零 error——api.md §7.2:845 v1.21 注；
无注入面零行为直通）；writer 为真节点（批次 4，`nodes/deep_writer.py`——按 outline
分节流式，只读 subagent_reports + 来源元数据 fuse_top_n 截断；**节点名注册 "writer"**
=R14③ messages 门控判据对齐面，stage_key="write" 与节点名解耦；失败兜底沿 reflect
先例不终止）；finalize 为真节点（批次 4，`nodes/deep_finalize.py`——引用统一编号
去重 + [n]↔sources 双向核对（越界剔除 + warning 三通道：done extra.citation_dropped
+ errors[] + AgentLog）+ 账本核验 + answer_md/report_md 持久化投影 + usage_total
终值回填；纯编排面零 LLM 零 IO；**write done 帧唯一归属本节点**——writer 只发
running 推进帧，规避双 done 帧观感〔盘点 decisions[3]〕）；degraded_writer 为真节点
（批次 4，`nodes/deep_degraded_writer.py`——仅 timeout/budget 触发〔route_guards 条件
边隔离，正常轮结构性不可达〕、一次 LLM 调用 30s 包络〔thinking off——包络驱动〕、
已收集内容降级报告 + 机械前置「研究未完成」显著标注、失败机械速览兜底不终止、
引用核对内联承载〔降级路径直通 END 不进 finalize〕、fallback_token 整块单事件 +
write done 裸帧〔盘点 decisions[4]〕）。
发射的 custom 信号序列对齐 api.md §7.4 深度主干（863-868 行）的现行子集。M2 批次 1
起 plan 的 running 归 TurnRunner 图前发布（同 fast rewrite 先例——§4.3「首个 stage
≤1s」，图内不再自发 running 避免重复 seq），图内信号序列（现行子集）：

    stage(plan,done,extra.subtopics=N)
    → stage(search,running,extra.subagents[]) → sources(batch…)（research 内即时发射）
    → stage(read,running,label=阅读第 N 篇)… stage(read,done)
    → stage(reflect,running,label=反思第 n/{rounds} 轮,detail=补搜方向)（进补搜轮）
      → stage(search,running)（supplement 段——§7.4:866 相对序）…
      → stage(reflect,done)（回路退出帧）
    → stage(write,running,label=撰写第 1 节) → token…token（messages 流域）…（分节
      label 推进，writer 发）→ stage(write,done,extra.sections=N[,citation_dropped])
      （finalize 发——write 段唯一收束帧）

降级路径（guards trip → 条件边 → degraded_writer——ARCH §4.2:475-480/:480 DG --> E）：

    stage(write,running,label=撰写降级报告) → token（fallback_token 整块单事件）
    → stage(write,done)（裸帧——writer 路径 done 带 extra.sections 即两路径判别面）

- TurnRunner 分流：degraded_reason∈{timeout,budget} → turns.status=degraded +
  done(finish=degraded, degraded_reason=同值) 零 error（api.md §7.2:803/:845）；
- `graph` 模块级编译产物供 langgraph.json `deep` 入口与 registry 注册共用。
"""

from collections.abc import Mapping
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from app.agent.nodes.deep_code_exec import code_exec as code_exec_node
from app.agent.nodes.deep_degraded_writer import degraded_writer as degraded_writer_node
from app.agent.nodes.deep_finalize import finalize as finalize_node
from app.agent.nodes.deep_guards import guards as guards_node, route_guards
from app.agent.nodes.deep_planner import planner
from app.agent.nodes.deep_reflect import reflect, route_reflect
from app.agent.nodes.deep_research import research
from app.agent.nodes.deep_supplement import supplement as supplement_node
from app.agent.nodes.deep_writer import writer as writer_node
from app.agent.nodes.fast_file_gen import file_gen as file_gen_node
from app.agent.nodes.kb_gate import (
    approval_wait,
    deep_kb_gate,
    deep_route_after_gate,
    deep_route_after_planner,
    deep_route_by_approval,
)
from app.agent.state import DeepState
from app.core.config import sandbox_settings

#: finalize 出条件边目标表（M7 批次 2，REQ-075/OQ-55——file_gen 报告完成后可选段｜END）
_FINALIZE_TARGETS: list[str] = ["file_gen", END]


def route_after_finalize(state: Any, config: RunnableConfig | None = None) -> str:
    """finalize 出边（M7/REQ-075，api.md §7.4「deep 同构：stage(file_gen,*) 位于
    writer 之后」）：**四条件相与**才进 file_gen——``.env SANDBOX_ENABLED``（连接
    总闸，api.md §7.4:1156「前置四开关相与」第一开关，终审 #3 补进路由——对标
    deep code_exec 路由级三条件相与先例 code_exec.py:244 is_code_exec_enabled /
    deep_guards.route_guards:181；总闸关=零 stage 帧零 LLM 零沙箱）∧ Agent Spec
    ``file_gen.deep_enabled``（deep 独立灰度键，节缺失/非 True 一律关=缺省不可达）
    ∧ ``shadow`` 非 True（OQ-66 灰度次序闸门——与 fast 同款：shadow=true 落痕标定
    期零 stage 帧零沙箱零 LLM，seed 缺省 true；落痕面=planner
    extra.file_gen_intent，批次 3 已接——deep_planner stage(plan,done) extra，
    mode 与本闸门的 spec 灰度子谓词同源〔deep_enabled/shadow 两键镜像，键可省三
    形态终审 #12；总闸面不进 mode 镜像——deep_planner `_file_gen_intent_mode`〕）∧
    ``state.needs_file_gen is True``（planner 并列信号，OQ-55——不扩
    needs_code_exec）。任一不满足 → END（现状 finalize→END 直边行为逐字节，G3）。
    降级路径 guards→degraded_writer→END 结构性不经过本节点（降级报告无文件生成面）。"""
    if not sandbox_settings.enabled:
        return END
    spec_raw = state.get("spec") if isinstance(state, dict) else None
    section = spec_raw.get("file_gen") if isinstance(spec_raw, Mapping) else None
    if not isinstance(section, dict) or section.get("deep_enabled") is not True:
        return END
    if section.get("shadow") is True:
        return END
    if state.get("needs_file_gen") is True:
        return "file_gen"
    return END


def build_deep_graph() -> Any:
    """编译 deep 子图（M2 批次 4：ARCH §4.2 全拓扑接真——planner/research/reflect/
    supplement/guards/writer/finalize/degraded_writer 真节点 + 两处条件边（reflect
    出口 supplement/guards；guards 出口 writer/degraded_writer）。降级路径 guards →
    degraded_writer → END 直通（:480 DG --> E——不进 finalize，引用核对由
    degraded_writer 内联承载）；正常路径 guards → writer → finalize → END。

    B22 批次 4（deep 门独立灰度，plan §3.3 / ARCH v1.83 §4.2 分期注）：START 条件
    入口（approval_choice 在场=阶段 2 直达 research 跳过 planner——planner 产物
    持久化恢复）+ planner 条件边（deep_enabled armed → kb_gate；否则 research
    现状逐字节）+ kb_gate 条件边（await → approval_wait 空操作终结｜web_only/
    hybrid → research 同一执行继续——deep 无 Send 形态，消费面=子代理工具）。
    G3：deep_enabled 缺省 false 时门分支不可达、存量路径执行序零变化（条件边与
    普通边执行面等价零事件差异）。"""
    builder = StateGraph(DeepState)
    builder.add_node("planner", planner)
    builder.add_node("research", research)
    builder.add_node("reflect", reflect)
    builder.add_node("supplement", supplement_node)
    builder.add_node("guards", guards_node)
    builder.add_node("writer", writer_node)
    builder.add_node("finalize", finalize_node)
    builder.add_node("degraded_writer", degraded_writer_node)
    # M4 批次 1 段 2（REQ-023）：code_exec 可选节点（ARCH §4.2 mermaid G→CX→WR；
    # api.md §7.4 v1.42 code_exec 形态段——route_guards 三条件相与才路由，缺省
    # writer 逐字节 G3；快速模式永不挂载=fast 图结构哨兵单测锁死）
    builder.add_node("code_exec", code_exec_node)
    # M7 批次 2（REQ-075/OQ-55）：file_gen 可选节点——**复用 fast 执行核心同一函数**
    # （ARCH §4.2 v1.116「与 fast 同一预检函数/执行器共享」；数据源=writer 终稿正文
    # answer_md——finalize 持久化投影键；deep_enabled 灰度键独立于 fast_enabled，
    # G3 缺省关=分支不可达现状逐字节；降级路径 degraded_writer 直达 END 结构性不达）
    builder.add_node("file_gen", file_gen_node)
    builder.add_node("kb_gate", deep_kb_gate)
    builder.add_node("approval_wait", approval_wait)
    builder.add_conditional_edges(START, deep_route_by_approval, ["planner", "research"])
    builder.add_conditional_edges(
        "planner", deep_route_after_planner, ["kb_gate", "research"]
    )
    builder.add_edge("research", "reflect")
    builder.add_conditional_edges(
        "reflect", route_reflect, {"supplement": "supplement", "guards": "guards"}
    )
    builder.add_edge("supplement", "reflect")
    builder.add_conditional_edges(
        "guards",
        route_guards,
        {"writer": "writer", "degraded_writer": "degraded_writer", "code_exec": "code_exec"},
    )
    builder.add_conditional_edges(
        "kb_gate", deep_route_after_gate, ["approval_wait", "research"]
    )
    builder.add_edge("code_exec", "writer")
    builder.add_edge("writer", "finalize")
    # M7：finalize 出条件边（file_gen｜END——原 add_edge("finalize", END) 直边的
    # 条件化改写，缺省逐字节，route_after_finalize G3 锁）
    builder.add_conditional_edges("finalize", route_after_finalize, _FINALIZE_TARGETS)
    builder.add_edge("degraded_writer", END)
    builder.add_edge("approval_wait", END)
    return builder.compile()


graph = build_deep_graph()
