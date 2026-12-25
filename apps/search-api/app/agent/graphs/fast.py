"""fast 模式子图（B3 五节点全部接真 + B19 kb_search 接真——ARCH §4.1）。

节点序列 rewrite → [Send 扇出] web_search×N + kb_search×N → merge_dedupe →
fuse_rerank → [纠错条件边] synthesis｜rewrite(纠错回边)（节点名 = api.md §7.2
stage_key），信号序列对齐 api.md §7.4 快速主干：

    stage(rewrite,r→d) → stage(search,r) → stage(search,d,progress)×N
    → sources(归并终态集) → images(可选，≤3 张) → stage(write,running,label=综合中)
    → token…token（messages 流） → stage(write,done)

- rewrite（1/5）出条件边多目标（v1.44 B9③ direct / v1.51 recall / B19 kb_route 三档
  hybrid 双 Send｜kb_first/kb_only 单 kb Send——判定序与降级归 kb_route.resolve_）：
  `search_strategy ∈ {direct, recall}` → synthesis（免检索直达，绕过检索段；判定先于
  空 queries）/ 空 queries → merge_dedupe / 其余 → Send 扇出（hybrid 双通道 Send）；
  merge_dedupe（2/5 RRF 融合收口）/ web_search（3/5 Send 扇出）/ kb_search（B19 五步
  闭环——双通道独立 3s 包络 + filter_candidates 顺序锁 + 语料空短路）/
  fuse_rerank（4/5 KB 命中 rerank+基数上界 30 截取+topN+snippet≤500+sources 发射点+
  images 选图发射）；
- **B19 纠错回边**（plan §4.4）：fuse_rerank 出条件边 `route_after_fuse`——确定性
  gate 判不足（kb_first/kb_only ∧ correction_enabled ∧ 轮帽未达 ∧ 零命中∨top1<阈值∨
  来源数不足）→ `Send("rewrite", {**state, correction_round: round+1})` 纠错第二趟
  （强制 hybrid=web+kb 并行补查）；否则 synthesis（correction_enabled=false 灰度缺省
  =现状路径直达）；synthesis（5/5——chat 模型流式，token/thinking 经 messages 流）；
- token/thinking 不走 custom 流（messages 流承载——§6.1 messages 过滤：仅 fast synthesis
  节点增量映射，R14③）；
- done 不由图发射：done 归 TurnRunner 落库终态后自发布（images 由 fuse_rerank 发射——
  api.md §7.2 v1.12：轮内至多一次、≤3 张、无图不发）；
- 最小检索分支（answerable=true）= rewrite 产出 + synthesis 提示词切分（节点内实现）；
- direct 分支（search_strategy=direct，v1.44）= 条件边直达 synthesis（零检索段）。
"""

from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from collections.abc import Mapping

from app.agent.nodes.fast_file_gen import file_gen
from app.agent.nodes.fast_rewrite import rewrite
from app.agent.nodes.fuse_rerank import fuse_rerank
from app.agent.nodes.kb_gate import approval_wait, kb_gate, route_after_gate, route_by_approval
from app.agent.nodes.kb_route import correction_round_of, kb_supply_verdict
from app.agent.nodes.kb_search import kb_search
from app.agent.nodes.merge_dedupe import merge_dedupe
from app.agent.nodes.synthesis import synthesis
from app.agent.nodes.web_search import search_fanout, web_search
from app.agent.state import FastState
from app.core.config import sandbox_settings

#: rewrite 条件边目标表（目标侧——recall 与 direct 共用 synthesis；B19 +`"kb_search"`
#: 第五目标〔plan §2.2 B6 钉定：search_fanout_targets 加 kb_search〕——子图内扩展、
#: 主图拓扑零改动；单测锁结构 `search_fanout_targets`）
search_fanout_targets: list[str] = ["web_search", "merge_dedupe", "synthesis", "kb_search"]

#: B22 HITL 门（v1.83 §4.1——rewrite 条件边第五目标：hitl armed 分支，plan §3.2；
#: 子图内扩展主图零改动 ADR-012 第三例；G3 缺省关闭=分支不可达现状逐字节）
_GATE_TARGET: str = "kb_gate"

#: kb_gate 出条件边目标表（route_after_gate：await→approval_wait｜pure_kb→merge_dedupe
#: 〔REQ-073/A59 三段置信带——KB 候选已由门节点写入 candidates，零 web/kb Send〕｜
#: web_only→web Send×N｜hybrid→现状 web+kb 双 Send——Send 动态目标不进静态表，本表为图
#: 校验声明面）
_GATE_OUT_TARGETS: list[str] = ["approval_wait", "merge_dedupe", "web_search", "kb_search"]

#: START 条件入口目标表（route_by_approval：无 approval_choice=rewrite〔阶段 1〕｜
#: 阶段 2：kb_only→merge_dedupe 零 kb Send〔KB 候选随初始 state 注入〕｜web_only→
#: web Send×N｜both/custom→web+kb 双 Send——plan §3.4/ARCH §4.1 :484）
_ENTRY_TARGETS: list[str] = ["rewrite", "merge_dedupe", "web_search", "kb_search"]

#: fuse_rerank 条件边目标表（B19 纠错回边——synthesis 直达｜rewrite 纠错第二趟）
_FUSE_TARGETS: list[str] = ["synthesis", "rewrite"]

#: synthesis 出条件边目标表（M7 批次 2，REQ-075/ADR-024——file_gen 正文后独立节点
#: 「分支优先级低于纠错回边」即拓扑位：synthesis 已产正文、done 之前；G3 缺省关=
#: route 恒 END=现状 synthesis→END 直边行为逐字节）
_SYNTHESIS_TARGETS: list[str] = ["file_gen", END]


def route_after_synthesis(state: Any, config: RunnableConfig | None = None) -> str:
    """synthesis 出边（M7/REQ-075）：**四条件相与**才进 file_gen——``.env
    SANDBOX_ENABLED``（连接总闸，api.md §7.4:1156「前置四开关相与」第一开关，终审
    #3 补进路由——对标 deep code_exec 路由级先例 code_exec.py:244 is_code_exec_enabled
    /deep_guards.route_guards:181；总闸关=零 stage 帧零 LLM 零沙箱，轮结构性到不了
    file_gen）∧ Agent Spec ``file_gen.fast_enabled``（灰度键，节缺失/非 True 一律
    关=缺省不可达）∧ ``shadow`` 非 True（OQ-66 灰度次序闸门：shadow=true=落痕标定
    期，零 stage 帧零沙箱零 LLM——seed 缺省 true，用户先翻 fast_enabled 而 shadow
    未翻时本闸保持零行为；落痕面=rewrite extra.file_gen_intent，批次 3 已接——
    mode 与本闸门的 spec 灰度子谓词同源〔fast_enabled/shadow 两键镜像，键可省三
    形态终审 #12；总闸面不进 mode 镜像——fast_rewrite `_file_gen_intent_mode`〕）∧
    ``state.needs_file_gen is True``（rewrite 信号，M7 批次 3 起由 rewrite 产出——
    fast_rewrite `_apply_file_gen_signal`，needs=false 零键）。任一不满足 → END
    （现状直边行为逐字节，G3）。"""
    if not sandbox_settings.enabled:
        return END
    spec_raw = state.get("spec") if isinstance(state, dict) else None
    section = spec_raw.get("file_gen") if isinstance(spec_raw, Mapping) else None
    if not isinstance(section, dict) or section.get("fast_enabled") is not True:
        return END
    if section.get("shadow") is True:
        return END
    if state.get("needs_file_gen") is True:
        return "file_gen"
    return END


def route_after_fuse(state: Any, config: RunnableConfig | None = None) -> Send | str:
    """fuse_rerank 出边（B19 纠错回边——plan §4.4「轮帽 1 次，子图内条件边」）。

    确定性信号 gate 判不足（`kb_supply_verdict`——零 LLM 纯函数；判定谓词含
    correction_enabled 灰度开关与轮帽）→ `Send("rewrite", {**state, correction_round:
    round+1})` 纠错第二趟（rewrite 入口自持 running 帧 + 强制 hybrid + 反馈注入；
    轮帽持久化由 rewrite update 落 state）；判足/灰度关闭/轮帽命中 → `"synthesis"`
    （现状路径）。拓扑零新增节点——Send 回边为 ADR-012 子图内扩展。
    """
    if kb_supply_verdict(state):
        return "synthesis"
    payload = dict(state)
    payload["correction_round"] = correction_round_of(state) + 1
    return Send("rewrite", payload)


def build_fast_graph() -> Any:
    """编译 fast 子图（五节点拓扑 + B19 kb_search/纠错条件边 + B22 审批门两节点；
    主图拓扑零改动）。"""
    builder = StateGraph(FastState)
    builder.add_node("rewrite", rewrite)
    builder.add_node("web_search", web_search)
    builder.add_node("kb_search", kb_search)
    builder.add_node("merge_dedupe", merge_dedupe)
    builder.add_node("fuse_rerank", fuse_rerank)
    builder.add_node("synthesis", synthesis)  # 节点名=节点语义（§6.1 messages 过滤判定面）；stage_key=write 在节点内发射
    # M7 批次 2（REQ-075）：正文后独立 file_gen 节点（子图内条件边扩目标第四例，
    # ADR-012 拓扑边界；主图零改动）——G3 缺省关=分支不可达现状逐字节
    builder.add_node("file_gen", file_gen)
    # B22 审批门两节点（plan §3.2——G3 缺省关闭=两节点不可达现状逐字节）
    builder.add_node(_GATE_TARGET, kb_gate)
    builder.add_node("approval_wait", approval_wait)
    # START 条件入口（plan §3.4 两阶段恢复）：无 approval_choice=rewrite（阶段 1，
    # 现状 START→rewrite 边的条件化改写行为逐字节）；阶段 2 按 approval_choice 分支
    # （kb_only 直达 merge_dedupe——KB 候选已随初始 state 注入不发 kb Send）
    builder.add_conditional_edges(START, route_by_approval, _ENTRY_TARGETS)
    # Send 扇出：rewrite 出边按 rewritten_queries 产 Send（hybrid=web+kb 双 Send、
    # kb_first/kb_only=单 kb Send；direct/recall 直达 synthesis——目标复用，子图内改；
    # B22 hitl armed=kb_gate 门分支）
    builder.add_conditional_edges("rewrite", search_fanout, [*search_fanout_targets, _GATE_TARGET])
    # B22 门出条件边四叉（await→approval_wait｜pure_kb→merge_dedupe｜
    # web_only→web Send×N｜hybrid→现状双 Send；REQ-073/A59 zones 三段后四出）
    builder.add_conditional_edges(_GATE_TARGET, route_after_gate, _GATE_OUT_TARGETS)
    builder.add_edge("web_search", "merge_dedupe")
    builder.add_edge("kb_search", "merge_dedupe")  # B19：merge_dedupe=唯一汇聚节点（WS→MG←KS）
    builder.add_edge("merge_dedupe", "fuse_rerank")
    # B19 纠错回边：fuse_rerank 出条件边（synthesis｜rewrite 第二趟）——零新节点
    builder.add_conditional_edges("fuse_rerank", route_after_fuse, _FUSE_TARGETS)
    # M7：synthesis 出条件边（file_gen｜END——原 add_edge("synthesis", END) 直边的
    # 条件化改写，行为缺省逐字节，route_after_synthesis G3 锁）
    builder.add_conditional_edges("synthesis", route_after_synthesis, _SYNTHESIS_TARGETS)
    builder.add_edge("approval_wait", END)  # 空操作终结节点——图自然 END（两阶段挂起面）
    return builder.compile()


graph = build_fast_graph()
