"""unit 层：主图壳接真路由（B3 第 0 步接真 + 节点 1-3/5 接真后复验——ARCH §4.0/ADR-012）
+ fast/deep 子图事件序列 + 状态契约（R14①）。

钉住的语义（冻结契约，逐条对应测试）：
- 路由双层兜底（ARCH §4.0 / nacos-config.md §3 routing 节 v1.19 键域口径）：
  - 正常路径：读**轮内 spec.routing 快照**（state["spec"]，TurnRunner 发起时捕获注入，
    OQ-11 同源）∩ GRAPH_REGISTRY → mode → 图名（targets={mode: graphName}，mode 键与
    图名 value 分离，不假设同名）；
  - 层① routing 整节缺失/读取异常/校验失败 → 代码内置默认表 + AgentLog WARNING 一次；
  - 层② 节有效但 mode 行缺失或 modes[mode] 指向未注册图名 → 经 modes[default_mode]
    解析图名兜底 + WARNING 一次；
  - 路由函数无 LLM、无 IO、亚毫秒、零图内信号；兜底不重写 turns.mode（审计口径）；
- fast 事件序列（B3 节点 1-3/5 接真后）：rewrite（LLM 假体）→ search 扇出
  （running×1 + done×N 带 progress）→ sources(batch=归并候选) → write 桩 token 流；
  web_search 走假 registry（可冻结链经 configurable 注入，零网络）；
- deep 序列（M2 批次 4：planner/research/reflect/supplement/guards/writer 接真——write
  桩已被 writer 真节点替换，LLM 假体直注）：plan done 带 extra.subtopics
  （api.md §7.4 钉死形态），planner LLM 假体直注（test_deep_planner.py 锁节点语义）；
- 状态契约（R14①）：MainState 投影薄壳 ⊇ FastState 输入字段（TurnRunner 注入面），
  产出键同名声明经顶层 updates 回填；candidates/errors 带 add、degraded 带或 reducer
  （Send 扇出并行副本正确合并——键集不变）；
- deep 产出投影（M2 批次 1，R14①）：MainState 同名声明 DeepState 全部产出键且类型
  逐键对齐（deep 子图产出→主图回填不丢失）；degraded/errors 沿用既有横切声明，
  deep 扇出 reducer 留批次 2 research 接入时再定；
- 主图拓扑契约（B13）：START→safety_check（普通边，输入安全 Layer 1 pre_route）→
  route_by_mode 条件边原样后移（fast/deep 两目标 conditional=True，无 START 直达
  旧边）；主图 channel 含 safety 两键（safety_category/safety_action——拒绝语义走
  ContentRejectedError 异常通道，safety_blocked 死键已删）
  且 FastState/DeepState 不加（Layer 2 走异常不上 state）；直通轮零 safety 信号——
  事件序列与 B3 形态逐字节一致（fixture spec 显式装载空词表 safety 节零告警）。
"""

import operator
import time
import typing
from collections.abc import Mapping
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig

from app.agent.graphs.main import DEFAULT_GRAPH, graph as main_graph, route_by_mode
from app.agent.graphs.registry import GRAPH_REGISTRY
from app.agent.nodes import fuse_rerank as fuse_module
from app.agent.nodes import merge_dedupe as merge_module
from app.agent.state import DeepState, FastState, MainState, TravelState
from app.agent.tools.registry import ReadChain, SearchChain, ToolRegistry


async def _run(
    payload: dict[str, Any],
    config: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """跑主图：收集 custom 信号序列 + 最终 state（updates 顶层合并）。

    调用面镜像 TurnRunner（ARCH §6.1）：astream + subgraphs=True，事件形状
    (namespace, mode, chunk)——custom 即图内信号，updates 顶层 (namespace=())
    按 node 名合并得最终 state 投影。
    """
    signals: list[dict[str, Any]] = []
    final: dict[str, Any] = {}
    async for namespace, stream_mode, chunk in main_graph.astream(
        payload, config=config, stream_mode=["custom", "updates"], subgraphs=True
    ):
        if stream_mode == "custom":
            signals.append(chunk)
        elif namespace == ():  # 顶层 updates：{node_name: state_delta}
            for node_update in chunk.values():
                # B13：safety_check 直通返回 {} → LangGraph updates 记 {node: None}
                # （空更新帧形态，turn_service 顶层合并同防护）——None 非 state 增量，跳过
                if isinstance(node_update, Mapping):
                    final.update(node_update)
    return signals, final


#: 接真语义的标准 spec 快照（TurnRunner 注入形态；routing 初值恒等 fast→fast/deep→deep）。
#: B13：safety 节显式装载（load_safety_config 合法形态零告警——缺节会刷 fail-open
#: WARNING 打破「正常路径零告警」断言）；空词表零命中零 grey → safety_check 零更新直通。
_ROUTING_SPEC: dict[str, Any] = {
    "routing": {"default_mode": "fast", "modes": {"fast": "fast", "deep": "deep"}},
    "safety": {
        "enabled": True,
        "mode": "hybrid",
        "danger_terms": [],
        "profanity_terms": [],
        "grey_rules": [],
    },
}


@pytest.fixture(autouse=True)
def _mock_llm_nodes(monkeypatch: pytest.MonkeyPatch) -> None:
    """rewrite/synthesis/deep planner/deep research/deep reflect 已接真（fast 节点
    1/5+5/5 + deep planner+research+reflect）：路由/序列测试不依赖真 LLM——fixture
    假体直注（rewrite/planner/reflect 结构化输出 + synthesis 流式 content + research
    派发桩，零网络）。

    research 桩形态：主协调器模型单帧纯文本收尾（零 task 派发）→ research 节点零子代理
    运行（序列测试只验事件骨架——子代理语义由 test_deep_research.py 锁定）。
    reflect 桩形态：首判 sufficient（gaps 清空）→ 回路退出发 reflect done（补搜回路
    循环语义由 test_deep_reflect.py 锁定）。"""
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    from app.agent.nodes import deep_planner as deep_planner_module
    from app.agent.nodes import deep_reflect as deep_reflect_module
    from app.agent.nodes import deep_research as deep_research_module
    from app.agent.nodes import deep_writer as deep_writer_module
    from app.agent.nodes import fast_rewrite as rewrite_module
    from app.agent.nodes import synthesis as synthesis_module

    class _Chain:
        async def ainvoke(self, prompt: Any, config: Any = None) -> dict[str, Any]:
            return {
                "queries": ["langgraph 条件边检索"],
                "query_type": "factoid",
                "answerable_from_knowledge": False,
                "time_range": None,
                "memory_directive": None,
            }

    class _RewriteModel:
        def with_structured_output(
            self, schema: Any, *, method: str | None = None, **kw: Any
        ) -> _Chain:
            return _Chain()

    class _PlanChain:
        async def ainvoke(self, prompt: Any, config: Any = None) -> dict[str, Any]:
            return {
                "subtopics": ["deep planner 桩期子课题一", "deep planner 桩期子课题二"],
                "outline": [
                    {"section": "背景", "intent": "问题背景与信息面"},
                    {"section": "分析", "intent": "各子课题证据综合"},
                ],
                "query_type": "multi_facet",
                "time_range": None,
                "memory_directive": None,
            }

    class _PlannerModel:
        def with_structured_output(
            self, schema: Any, *, method: str | None = None, **kw: Any
        ) -> _PlanChain:
            return _PlanChain()

    class _ReflectChain:
        async def ainvoke(self, prompt: Any, config: Any = None) -> dict[str, Any]:
            return {"sufficient": True, "gaps": []}  # 首判 sufficient → 回路退出

    class _ReflectModel:
        def with_structured_output(
            self, schema: Any, *, method: str | None = None, **kw: Any
        ) -> _ReflectChain:
            return _ReflectChain()

    class _SynthModel:
        async def astream(self, messages: Any, config: Any = None, **kw: Any) -> Any:
            from langchain_core.messages import AIMessageChunk

            for piece in ("综合回答正文[1]。", "结论[2]。"):
                yield AIMessageChunk(content=piece)

    class _WriterModel:
        """deep writer 流式假体（批次 4 writer 接真）：三片报告正文，标题与 planner
        假体大纲逐字一致（背景/分析——分节 label 推进可观测）。"""

        async def astream(self, prompt: Any, config: Any = None, **kw: Any) -> Any:
            from langchain_core.messages import AIMessageChunk

            for piece in DEEP_WRITER_PIECES:
                yield AIMessageChunk(content=piece)

    class _ResearchMainModel(GenericFakeChatModel):
        """派发桩：单帧纯文本收尾（零 task 派发）——bind_tools 返回 self（探针同款）。"""

        def bind_tools(self, tools: Any, **kwargs: Any) -> "_ResearchMainModel":  # noqa: ANN201
            return self

    monkeypatch.setattr(rewrite_module, "build_light_model", lambda mapping: _RewriteModel())
    monkeypatch.setattr(synthesis_module, "build_chat_model", lambda alias, **kw: _SynthModel())
    monkeypatch.setattr(deep_planner_module, "build_chat_model", lambda alias, **kw: _PlannerModel())
    monkeypatch.setattr(deep_reflect_module, "build_chat_model", lambda alias, **kw: _ReflectModel())
    monkeypatch.setattr(deep_writer_module, "build_chat_model", lambda alias, **kw: _WriterModel())
    monkeypatch.setattr(
        deep_research_module,
        "build_chat_model",
        lambda alias, **kw: _ResearchMainModel(messages=iter([AIMessage(content="零派发汇总收尾。")])),
    )
    monkeypatch.setattr(
        deep_research_module,
        "_subagent_model",
        lambda alias, index: _ResearchMainModel(messages=iter([AIMessage(content="保留。")])),
    )


def _warnings(log_records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in log_records if r["level"].name == "WARNING"]


def _route_warnings(log_records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """路由域（extra.graph == "main"）WARNING——层①/层②告警断言面。

    B13 起 safety_check 在 spec 缺 safety 节时另发 safety 域 fail-open 告警
    （AgentLog.graph="safety"，独立防线独立告警）——域过滤后互不串扰。
    """
    return [
        r
        for r in log_records
        if r["level"].name == "WARNING" and r["extra"].get("graph") == "main"
    ]


# ---- 假搜索源（web_search 可冻结链经 configurable 注入，零网络）----


#: synthesis 假体答案（fixture astream 拼接；引用 [1][2] 对应假候选两条）
SYNTH_MOCK_ANSWER_MD = "综合回答正文[1]。结论[2]。"

#: deep writer 假体报告（批次 4 writer 接真——分片含「## 背景」「## 分析」标题，
#: 与 planner 假体大纲逐字一致 → 分节 label 推进可观测；**零引用标记**——research
#: 零派发桩形态账本为空，finalize 引用核对会把 [n] 作越界剔除，假体正文按无源
#: 报告形态构造）
DEEP_WRITER_PIECES: list[str] = [
    "# 调研报告\n\n## 摘要\n\n核心发现。\n\n## 目录\n\n- 背景\n- 分析\n\n",
    "## 背景\n\n背景内容。\n\n",
    "## 分析\n\n分析内容。\n\n## 结论\n\n收束。",
]
DEEP_WRITER_MOCK_ANSWER_MD = "".join(DEEP_WRITER_PIECES)

#: 假 tavily 结果（确定性两候选；a/b 两 URL 供归并断言）
FAKE_TAVILY_RESULTS: list[dict[str, Any]] = [
    {"url": "https://docs.langgraph.dev/send", "title": "Send API", "snippet": "Send 扇出", "score": 0.92},
    {"url": "https://docs.langgraph.dev/state", "title": "State", "snippet": "状态归并", "score": 0.85},
]


class _FakeRegistry(ToolRegistry):
    """registry 假体：tavily 返回确定性候选；凭证全绿（凭证面由白名单测试单独锁）。"""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, str, str | None]] = []

    async def search(
        self, query: str, source: str, *, time_range: str | None = None, top_k: int = 5,
            retry_sink: dict[str, int] | None = None
    ) -> list[dict[str, Any]]:
        self.calls.append((query, source, time_range))
        if source == "tavily":
            return [
                {**item, "origin": "tavily"} for item in FAKE_TAVILY_RESULTS
            ]
        return []

    def credential_ready(self, server: str) -> bool:  # 单测环境零凭证依赖
        return True


def _search_config(registry: _FakeRegistry | None = None) -> dict[str, Any]:
    """TurnRunner 注入形态的 configurable（冻结链 [tavily] + 假 registry）。"""
    return {
        "configurable": {
            "search_chain": SearchChain(
                sources=["tavily"], backup=None, degraded=False, detail="tavily"
            ),
            "tools_registry": registry if registry is not None else _FakeRegistry(),
        }
    }


def _deep_config(registry: _FakeRegistry | None = None) -> dict[str, Any]:
    """deep 轮 TurnRunner 注入形态（M2 批次 2 增量 read_chain——research 消费面）。

    research 节点 fail-fast 面（搜索链未注入/为空 → SearchChainUnavailable 500201 族）
    需要链在场；读取链本配置给主位 [firecrawl]（派发桩不派发 task，读取面不触网）。"""
    return {
        "configurable": {
            "search_chain": SearchChain(
                sources=["tavily"], backup=None, degraded=False, detail="tavily"
            ),
            "read_chain": ReadChain(
                sources=["firecrawl"], backup=None, degraded=False, detail="firecrawl"
            ),
            "tools_registry": registry if registry is not None else _FakeRegistry(),
        }
    }


def _signals_masking_placeholder_ids(signals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """掩码 sources.batch[].source_id（uuid 占位每次生成，由 TurnRunner 回写行 id——契约断言其余键）。"""
    masked: list[dict[str, Any]] = []
    for signal in signals:
        if signal.get("type") == "sources":
            signal = {
                **signal,
                "batch": [{**item, "source_id": "<masked>"} for item in signal["batch"]],
            }
        masked.append(signal)
    return masked


def _fast_expected(registry: _FakeRegistry) -> list[dict[str, Any]]:
    """api.md §7.4 快速主干（B3 节点 1-3/5 接真后）：rewrite(LLM 假体) → search 扇出
    （running×1 + done×1 带 progress）→ sources(归并候选) → write 桩 token 流。"""
    batch = fuse_module._source_item  # noqa: SLF001 —— 测试同构复用占位回写前的条目构造
    merged = merge_module.merge_candidates(
        [{**item, "origin": "tavily"} for item in FAKE_TAVILY_RESULTS]
    )
    # token 不在 custom 流（§6.1 messages 域——route 测试只收 custom）
    return [
        # running 已由 TurnRunner 图前发布（§4.3）；v1.20 起 done.extra 恒带 strategy
        {
            "type": "stage",
            "stage_key": "rewrite",
            "status": "done",
            "extra": {"strategy": "web"},
        },
        {"type": "stage", "stage_key": "search", "status": "running", "detail": "tavily"},
        {
            "type": "stage",
            "stage_key": "search",
            "status": "done",
            "progress": {"current": 1, "total": 1},
            "detail": "tavily×2",
        },
        {
            "type": "sources",
            "batch": [
                {**batch(candidate, ref_no), "source_id": "<masked>"}
                for ref_no, candidate in enumerate(merged, start=1)
            ],
            "total": len(merged),
        },
        {"type": "stage", "stage_key": "write", "status": "running", "label": "综合中"},
        {"type": "stage", "stage_key": "write", "status": "done"},
    ]


def test_registry_exposes_two_stub_graphs() -> None:
    """GRAPH_REGISTRY 注册编译图（langgraph.json 入口的子图键）。

    travel 批次 2 第一段扩 third 子图（ADR-012 registry+routing 两步接入第四例——
    REQ-079/M8，批次 2 任务 mandated 注册；关闸期 spec.travel.enabled=false 行为零
    变化，断言随 mandate 同批更新）。"""
    assert set(GRAPH_REGISTRY) == {"fast", "deep", "travel"}


def test_travel_batch4_output_keys_projected() -> None:
    """travel 批次 4 扩三键双侧投影锁（R14① 增量——钉定书 §九 C 路）：travel_plan/
    travel_conflict_round/travel_artifacts 在 TravelState 产出与 MainState 同名回填
    两侧在位（回路计数面/TripPlan 载体/登记行旁路捕获源）。"""
    batch4_keys = {"travel_plan", "travel_conflict_round", "travel_artifacts"}
    assert batch4_keys <= set(TravelState.__annotations__)
    assert batch4_keys <= set(MainState.__annotations__)


# ---- 主图拓扑契约（B13：START→safety_check→条件边后移）----


def test_main_graph_topology_start_safety_check_then_route() -> None:
    """拓扑契约（B13 + 批次 2a ADR-M3）：START→safety_check 普通边；safety_check→
    summarize 普通边（ADR-M3 摘要节点——未达阈值直通 {} 零信号）；route_by_mode
    条件边归属 summarize（**函数与 targets 零改动**——fast/deep 两目标 +
    conditional=True）；无 START 直达子图的旧边。"""
    assert {"safety_check", "summarize", "fast", "deep"} <= set(main_graph.nodes)
    edges = {(e.source, e.target, e.conditional) for e in main_graph.get_graph().edges}
    assert ("__start__", "safety_check", False) in edges
    assert ("safety_check", "summarize", False) in edges
    assert ("summarize", "fast", True) in edges
    assert ("summarize", "deep", True) in edges
    assert not any(
        source == "__start__" and target != "safety_check"
        for source, target, _ in edges
    )


def test_main_graph_channels_include_safety_keys_only_on_main() -> None:
    """主图 channel 含 safety 两键（safety_check 节点产出/标注通道；safety_blocked
    死键已删——拒绝轮走 ContentRejectedError 异常，无 state 消费面）；子图 state 不加
    （Layer 2 拦截走 ContentRejectedError 异常不上 state——B13 契约行）。"""
    from app.agent.state import DeepState, FastState, MainState

    keys = {"safety_category", "safety_action"}
    assert keys <= set(MainState.__annotations__)
    assert keys <= set(main_graph.channels)
    assert "safety_blocked" not in MainState.__annotations__
    assert "safety_category" not in FastState.__annotations__
    assert "safety_category" not in DeepState.__annotations__


def test_memory_inventory_keys_projected_all_three_states() -> None:
    """盘点 sidecar 两键 R14② 三态同名投影 + main_graph.channels 可见（防单侧漏注）。"""
    from app.agent.state import DeepState, FastState, MainState

    keys = {"memory_inventory_block", "memory_inventory_hits"}
    assert keys <= set(MainState.__annotations__)
    assert keys <= set(FastState.__annotations__)
    assert keys <= set(DeepState.__annotations__)
    assert keys <= set(main_graph.channels)


#: FastState 输入字段（TurnRunner 注入面；ARCH §4.1 + 批次 2a ADR-M3）
_FAST_INPUT_KEYS = {
    "turn_id",
    "thread_id",
    "user_id",
    "mode",
    "query",
    "chat_model_key",
    "messages",  # ADR-M3：checkpointer 短期记忆通道（add_messages；history/history_recall
    #             两键已随 TurnRunner history 注入下线删除——MQ-2 不得并存）
    "summary",  # ADR-M3：running summary（summarize 节点产出）
    "parent_turn_id",  # REQ-017：深度报告后的 fast 追问自动挂（§2.4）——synthesis 渲染条件扩容判定面
    "parent_sources",  # REQ-017：父轮 sources URL 表（引用映射供给面；仅 parented fast 轮注入）
    "parent_block",  # REQ-017：父轮上下文块（批次 2a 新载体键——原 history_recall 末行搭车通道下线）
    "images",
    "vision_note",  # M4 批次 3（REQ-025）：附图转写成品块输入投影（注入链在 TurnRunner
    #                 前置步骤完成，state 值即图侧所见；仅附图且转写成功非空注入）
    "memory_inventory_block",  # v1.118 盘点全量注入 sidecar 两键（R14② 三态同名投影）
    "memory_inventory_hits",
    "spec",
    "query_lang",
}
#: FastState 产出键（子图节点更新 → 主图同名回填，TurnRunner 经顶层 updates 消费）
_FAST_OUTPUT_KEYS = {
    "answer_md",
    "query_type",
    "answerable_from_knowledge",
    "search_strategy",  # v1.44 B9②：rewrite 顺带产出（direct 条件边 + synthesis 变体消费）
    "time_range",
    "rewritten_queries",
    "candidates",
    "images_raw",
    "fused",
    "errors",
    "degraded",
    # v1.24 落痕批新增产出键（TurnRunner 审计行 gate_payload 源）；历史 kb_gate_*
    # 键未入本基线集属基线遗留面（本批只收录新键，不在同批扩围）
    "kb_gate_audit",
    # M7 批次 2（REQ-075 file_gen）：rewrite 信号两键（批次 3 接产出口）+ 节点产出两键
    "needs_file_gen",
    "file_kind",
    "file_gen_artifacts",
    "file_gen_error",
}
#: DeepState 产出键（M2 批次 1 投影扩展：deep 子图产出 → 主图同名回填不丢失——
#: planner/research/reflect/writer 产出 + 横切，api.md §7.4 深度序列的状态面）。
#: degraded/errors 在 MainState 沿用既有横切声明（fast 扇出 add/or reducer 语义不变，
#: DeepState 侧为普通类型）——deep 扇出 reducer 留批次 2 research 接入时再定（不预设计）。
_DEEP_OUTPUT_KEYS = {
    "subtopics",
    "outline",
    "subagent_reports",
    "visited_urls",
    "searched_queries",
    "snapshots",
    "collected_sources",
    "reflect_round",
    "gaps",
    "report_md",
    "answer_md",
    "usage_total",
    "degraded",
    "degraded_reason",
    "errors",
    # M4 批次 1 段 2（REQ-023 code_exec 链路三键——planner 信号/writer 注入块/产物清单）
    "needs_code_exec",
    "code_exec_summary",
    "code_exec_artifacts",
    # M7 批次 2（REQ-075 file_gen——planner 并列信号两键 + file_gen 节点产出两键，
    # OQ-55；与单元④ fast 侧键锁同步）
    "needs_file_gen",
    "file_kind",
    "file_gen_artifacts",
    "file_gen_error",
}
#: 本批新增的 deep 投影键（普通类型逐键对齐 DeepState）；degraded/subagent_reports
#: 不在内——degraded 维持普通布尔（两侧同型但批次 3 guards 再定）；subagent_reports
#: 两侧形态有意不同（M2 批次 2：DeepState 改 Annotated[add] 扇出合流、MainState 保持
#: 批次 1 普通类型零改动——deep 子图终态回填全量值，普通覆盖语义即正确投影）。
#: errors 两侧自此同注解（M2 批次 2 DeepState 同步改 Annotated[add]——在对齐域内）。
# 批次 2a ADR-M3：errors 移出对齐域——MainState 改普通类型（跨轮重置面，checkpointer
# 挂根图后 add 无法经输入重置）、DeepState 保留 Annotated[add]（子图内扇出合流）；
# degraded/subagent_reports 两键维持既有「有意不同型」排除。
_DEEP_TYPE_ALIGNED_KEYS = _DEEP_OUTPUT_KEYS - {"degraded", "subagent_reports", "errors"}


def test_main_state_projects_all_fast_inputs() -> None:
    """R14①：主图投影 ⊇ FastState 输入字段——TurnRunner 注入键零丢失直达子图。"""
    assert _FAST_INPUT_KEYS <= set(MainState.__annotations__)
    assert _FAST_INPUT_KEYS <= set(FastState.__annotations__)


def test_vision_note_projected_on_all_three_states() -> None:
    """M4 批次 3（T17 正向断言——投影锁是 ≤ 子集断言，防漏注解漂移）：`vision_note`
    在 MainState/FastState/DeepState **三 state 同注解**（`str`——成品块直注入）。
    键集归属已由 test_main_state_projects_all_fast_inputs 覆盖（_FAST_INPUT_KEYS
    +1 键随批）；本条补三 state 注解面：一处漏注解 → TurnRunner 注入键在对应
    子图被投影映射丢弃（vision_note 静默不达下游），回看 main_graph.channels
    同步锁死。"""
    annotations = {
        "MainState": MainState.__annotations__["vision_note"],
        "FastState": FastState.__annotations__["vision_note"],
        "DeepState": DeepState.__annotations__["vision_note"],
    }
    assert len(set(annotations.values())) == 1, annotations
    assert next(iter(annotations.values())) == str
    assert "vision_note" in main_graph.channels


def test_messages_projection_type_aligned_across_three_states() -> None:
    """R14①（批次 2a ADR-M3）：`messages`/`summary` 在主图壳与两张子图**同注解**——
    投影映射零类型漂移（messages=add_messages reducer 通道——checkpointer 跨轮持久面；
    summary=LastValue 字符串）。history/history_recall 两键已删（MQ-2：不得并存两套
    短期记忆机制）。"""
    import typing as _typing

    from langgraph.graph.message import add_messages

    for key, expected in (
        ("messages", None),  # Annotated 面——metadata 断言
        ("summary", str),
    ):
        annotations = {
            "MainState": _typing.get_type_hints(MainState, include_extras=True)[key],
            "FastState": _typing.get_type_hints(FastState, include_extras=True)[key],
            "DeepState": _typing.get_type_hints(DeepState, include_extras=True)[key],
        }
        assert len(set(map(repr, annotations.values()))) == 1, annotations
        if expected is not None:
            assert next(iter(annotations.values())) == expected
    assert "history" not in MainState.__annotations__
    assert "history_recall" not in MainState.__annotations__
    assert "history" not in FastState.__annotations__
    assert "history_recall" not in DeepState.__annotations__
    # messages 注解 = Annotated[list, add_messages]（metadata 面）
    hints = _typing.get_type_hints(MainState, include_extras=True)
    assert add_messages in getattr(hints["messages"], "__metadata__", ())
    assert "messages" in main_graph.channels
    assert "summary" in main_graph.channels


def test_main_state_backfills_all_fast_outputs() -> None:
    """R14①：FastState 产出键在主图壳同名声明——子图更新经顶层 updates 回填。"""
    assert _FAST_OUTPUT_KEYS <= set(MainState.__annotations__)
    assert _FAST_OUTPUT_KEYS <= set(FastState.__annotations__)


def test_main_state_backfills_all_deep_outputs() -> None:
    """R14①（M2 批次 1）：DeepState 产出键在主图壳同名声明——deep 子图产出经顶层
    updates 回填不丢失（report_md/usage_total/degraded_reason 等 TurnRunner 终态消费面）。"""
    assert _DEEP_OUTPUT_KEYS <= set(MainState.__annotations__)
    assert _DEEP_OUTPUT_KEYS <= set(DeepState.__annotations__)


def test_fast_graph_never_mounts_code_exec() -> None:
    """REQ-023 共识约束「快速模式永不挂载」结构哨兵：fast 编译图节点集物理不含
    code_exec（deep 图正向挂载对照）；B15 AST 哨兵先例同源——结构级保证非约定级。"""
    from app.agent.graphs.deep import graph as deep_graph
    from app.agent.graphs.fast import graph as fast_graph

    fast_nodes = set(fast_graph.get_graph().nodes)
    deep_nodes = set(deep_graph.get_graph().nodes)
    assert "code_exec" not in fast_nodes
    assert "code_exec" in deep_nodes


def test_main_state_deep_output_types_align_with_deep_state() -> None:
    """deep 产出投影类型逐键对齐 DeepState（M2 批次 1 立；批次 2 域修订）：投影键注解
    一致——回填值类型零漂移。errors 两侧自此同注解（批次 2 DeepState 同步 Annotated[add]
    ——扇出合流对齐 MainState 既有横切）；subagent_reports 两侧形态有意不同（DeepState
    add、MainState 批次 1 普通类型零改动——子图终态回填全量值），不在对齐域。"""
    for key in _DEEP_TYPE_ALIGNED_KEYS:
        assert (
            MainState.__annotations__[key] == DeepState.__annotations__[key]
        ), f"MainState.{key} 类型与 DeepState.{key} 不一致"


def test_deep_state_fanout_reducers_batch2() -> None:
    """M2 批次 2 reducer 改造（派单裁决）+ 批次 2a ADR-M3 修订：DeepState.subagent_
    reports/errors 用 Annotated[list, add] 支持扇出合流（research 门控/后续 supplement
    轮各自增量）；degraded 维持普通布尔；**MainState 侧 errors/degraded 改普通类型**
    （checkpointer 挂根图后全通道跨轮持久——add/or_ 无法经输入重置，前轮 errors 会
    污染后轮图内判据与 done.diagnostics；每轮子图恰一次回填写 → 普通 LastValue +
    TurnRunner 逐轮重置等价旧每轮 fresh-channels 语义）；subagent_reports 保持普通
    list（子图终态回填全量值即正确投影）。"""
    hints = typing.get_type_hints(DeepState, include_extras=True)
    assert operator.add in getattr(hints["subagent_reports"], "__metadata__", ())
    assert operator.add in getattr(hints["errors"], "__metadata__", ())
    assert getattr(hints["degraded"], "__metadata__", ()) == ()  # 普通布尔（无 reducer）
    main_hints = typing.get_type_hints(MainState, include_extras=True)
    assert getattr(main_hints["subagent_reports"], "__metadata__", ()) == ()  # 投影零改动
    assert getattr(main_hints["errors"], "__metadata__", ()) == ()  # 批次 2a 改普通（跨轮重置面）
    assert getattr(main_hints["degraded"], "__metadata__", ()) == ()  # 批次 2a 改普通


def test_state_query_type_literal_matches_rewrite_node() -> None:
    """state 层 QueryType 与 fast_rewrite 层逐字一致（v1.51 +navigational）。

    双源漂移防线（code-reviewer P1）：state 的 Literal 是图内 state 契约注解，node 侧
    Schema 是 LLM 输出校验面——两者任一缺失新枚举都会让「能产出但标注不认」或反之
    静默偏差；deep 批次按 state 注解对齐时尤易漏语义（navigational 仅 fast 输出）。
    """
    import typing as _typing

    from app.agent.nodes.fast_rewrite import QueryType as NodeQueryType
    from app.agent.state import QueryType as StateQueryType

    assert _typing.get_args(StateQueryType) == _typing.get_args(NodeQueryType)
    assert "navigational" in _typing.get_args(StateQueryType)


def test_state_search_strategy_literal_matches_rewrite_node() -> None:
    """MainState/FastState 的 search_strategy Literal 与 fast_rewrite 四值逐字一致。

    v1.51 +recall：state 侧缺值会让「rewrite 产出 recall、state 注解三值」的漂移
    在静态检查面静默（runtime 仍走得通，故必须单测锁死）。
    """
    import typing as _typing

    from app.agent.nodes.fast_rewrite import SearchStrategy
    from app.agent.state import FastState, MainState

    expected = _typing.get_args(SearchStrategy)
    assert _typing.get_args(MainState.__annotations__["search_strategy"]) == expected
    assert _typing.get_args(FastState.__annotations__["search_strategy"]) == expected
    assert "recall" in expected


def test_fast_candidates_channel_uses_add_reducer() -> None:
    """candidates/errors 承接 Send 扇出并行副本：Annotated[list, add] reducer；
    degraded 用或 reducer（任一副本降级即整轮降级）。"""
    hints = typing.get_type_hints(FastState, include_extras=True)
    assert operator.add in getattr(hints["candidates"], "__metadata__", ())
    assert operator.add in getattr(hints["errors"], "__metadata__", ())
    assert operator.or_ in getattr(hints["degraded"], "__metadata__", ())


def test_deep_state_skeleton_inputs_isomorphic_with_fast() -> None:
    """DeepState 骨架（B4 填）输入字段与 FastState 同构（ARCH §4.2「输入字段同构」）。"""
    assert _FAST_INPUT_KEYS <= set(DeepState.__annotations__)


def test_compiled_graphs_expose_projected_channels() -> None:
    """编译产物投影通道：主图壳与 fast 子图均建有 FastState 全字段 channel（R14① 物理通道）；
    deep 产出键在主图壳建有同名 channel（M2 批次 1——deep 回填的物理通道面）。"""
    fast_keys = _FAST_INPUT_KEYS | _FAST_OUTPUT_KEYS
    assert fast_keys <= set(main_graph.channels)
    from app.agent.graphs.fast import graph as fast_compiled

    assert fast_keys <= set(fast_compiled.channels)
    assert _DEEP_OUTPUT_KEYS <= set(main_graph.channels)


async def test_main_graph_accepts_full_fast_state_input() -> None:
    """运行期投影：TurnRunner 形态的全量输入注入主图——注入键保留 + 产出回填
    （批次 2a：history 键已删，messages 为 ADR-M3 注入形态）。"""
    payload: dict[str, Any] = {
        "mode": "fast",
        "query": "langgraph 状态投影",
        "spec": _ROUTING_SPEC,
        "turn_id": "t-1",
        "thread_id": "th-1",
        "user_id": "u-1",
        "chat_model_key": "qwen",
        "messages": [HumanMessage("上一问", id="m-prev"), AIMessage("上一答", id="m-prev-a")],
        "query_lang": "zh",
        "images": [],
    }
    final_state = await main_graph.ainvoke(payload, config=_search_config())

    assert final_state["turn_id"] == "t-1"
    assert final_state["thread_id"] == "th-1"
    assert final_state["query_lang"] == "zh"
    messages = final_state["messages"]
    assert isinstance(messages, list) and len(messages) >= 2  # 注入保留（合成应答追加）
    assert any(isinstance(m, HumanMessage) and m.content == "上一问" for m in messages)
    assert final_state["images"] == []
    assert final_state["spec"] == _ROUTING_SPEC
    assert final_state["answer_md"] == SYNTH_MOCK_ANSWER_MD


# ---- 路由接真（双层兜底，ARCH §4.0 / nacos-config §3 routing 节）----


async def test_route_fast_to_fast_subgraph(log_records: list[dict[str, Any]]) -> None:
    """路由一：轮内 spec.routing 快照 mode=fast → fast 子图；序列对齐 §7.4；正常路径零告警。"""
    registry = _FakeRegistry()
    signals, final = await _run(
        {"mode": "fast", "query": "langgraph 条件边怎么写", "spec": _ROUTING_SPEC},
        config=_search_config(registry),
    )

    assert final["answer_md"] == SYNTH_MOCK_ANSWER_MD
    assert [c["url"] for c in final["fused"]] == [item["url"] for item in FAKE_TAVILY_RESULTS]
    assert _signals_masking_placeholder_ids(signals) == _fast_expected(registry)
    assert _warnings(log_records) == []


async def test_route_deep_to_deep_subgraph(log_records: list[dict[str, Any]]) -> None:
    """路由二：轮内 spec.routing 快照 mode=deep → deep 子图（M2 批次 4 planner+
    research+reflect+writer 接真——reflect 桩首判 sufficient → 回路退出发 done，条件边
    guards 出口经 guards 直通 writer）；序列对齐 §7.4（plan done 带 extra.subtopics
    → search running 带 extra.subagents——派发桩零 task，无后续 read/sources 帧 →
    reflect done → write 分节 running×2 + done extra.sections）；产出经顶层 updates
    回填；零告警。"""
    signals, final = await _run(
        {"mode": "deep", "query": "多框架对比研究报告", "spec": _ROUTING_SPEC},
        config=_deep_config(),
    )

    assert final["answer_md"] == DEEP_WRITER_MOCK_ANSWER_MD
    assert final["subtopics"] == ["deep planner 桩期子课题一", "deep planner 桩期子课题二"]
    assert final["query_type"] == "multi_facet"
    # research 桩零派发：五产出键全量回写（空集——覆盖语义下显式空投影）
    assert final["subagent_reports"] == []
    assert final["visited_urls"] == [] and final["searched_queries"] == []
    assert final["snapshots"] == [] and final["collected_sources"] == []
    # reflect 桩首判 sufficient：gaps 清空、回路退出（supplement 未运行 → reflect_round 不落 state）
    assert final["gaps"] == []
    assert "reflect_round" not in final
    assert signals == _deep_expected()
    assert all(signal["type"] != "sources" for signal in signals)
    assert _warnings(log_records) == []


async def test_route_missing_mode_falls_back_to_default(log_records: list[dict[str, Any]]) -> None:
    """路由三：mode 行缺失 → 层②经 modes[default_mode] 解析图名兜底（fast）+ WARNING 一次。"""
    signals, final = await _run(
        {"query": "没有 mode 字段的输入", "spec": _ROUTING_SPEC}, config=_search_config()
    )

    assert final["answer_md"] == SYNTH_MOCK_ANSWER_MD
    warnings = _warnings(log_records)
    assert len(warnings) == 1
    assert warnings[0]["extra"]["graph"] == "main"


async def test_route_unregistered_mode_falls_back_with_warning(
    log_records: list[dict[str, Any]],
) -> None:
    """路由四：mode 指向未注册图（routing 无该行）→ 层②回落 default + WARNING（断言与 B2 同形）。"""
    signals, final = await _run(
        {"mode": "hyper", "query": "未注册模式", "spec": _ROUTING_SPEC}, config=_search_config()
    )

    assert final["answer_md"] == SYNTH_MOCK_ANSWER_MD
    warnings = _warnings(log_records)
    assert len(warnings) == 1
    assert "hyper" in warnings[0]["message"]
    assert DEFAULT_GRAPH in warnings[0]["message"]
    assert warnings[0]["extra"]["graph"] == "main"
    assert warnings[0]["extra"]["mode"] == "hyper"


async def test_routing_section_missing_uses_builtin_table_with_warning(
    log_records: list[dict[str, Any]],
) -> None:
    """层①：spec.routing 整节缺失 → 代码内置默认表 + WARNING 一次；内置表
    modes={fast:fast, deep:deep}——mode 按表命中各自子图（default_mode=fast 仅兜未命中行）。"""
    cases = [
        ("fast", SYNTH_MOCK_ANSWER_MD),
        ("deep", DEEP_WRITER_MOCK_ANSWER_MD),
    ]
    for mode, answer_md in cases:
        log_records.clear()
        registry = _FakeRegistry()
        signals, final = await _run(
            {"mode": mode, "query": "x"},
            config=_search_config(registry) if mode == "fast" else _deep_config(registry),
        )

        assert final["answer_md"] == answer_md
        warnings = _route_warnings(log_records)
        assert len(warnings) == 1, f"mode={mode} 应恰有一条层①告警"
        assert "内置默认" in warnings[0]["message"]
        assert warnings[0]["extra"]["graph"] == "main"
        assert warnings[0]["extra"]["mode"] == mode


async def test_routing_validation_failure_uses_builtin_table_with_warning(
    log_records: list[dict[str, Any]],
) -> None:
    """层①之「校验失败」（nacos-config §3 v1.19 键域口径）：default_mode 不在 modes 键域
    → 内置默认表 + WARNING 一次（路由面防御性复验，与 validator 拒收独立成防线）。"""
    bad_spec = {"routing": {"default_mode": "ultra", "modes": {"fast": "fast", "deep": "deep"}}}
    signals, final = await _run(
        {"mode": "fast", "query": "x", "spec": bad_spec}, config=_search_config()
    )

    assert final["answer_md"] == SYNTH_MOCK_ANSWER_MD
    warnings = _route_warnings(log_records)
    assert len(warnings) == 1
    assert "内置默认" in warnings[0]["message"]
    assert warnings[0]["extra"]["mode"] == "fast"


async def test_default_mode_resolved_via_modes(log_records: list[dict[str, Any]]) -> None:
    """default_mode 经 modes 解析为图名（v1.19 键域口径）：default_mode=deep 且 mode 缺失 → deep 兜底。"""
    spec = {"routing": {"default_mode": "deep", "modes": {"fast": "fast", "deep": "deep"}}}
    signals, final = await _run({"query": "x", "spec": spec}, config=_deep_config())

    assert final["answer_md"] == DEEP_WRITER_MOCK_ANSWER_MD
    warnings = _route_warnings(log_records)
    assert len(warnings) == 1
    assert "deep" in warnings[0]["message"]
    assert warnings[0]["extra"]["graph"] == "main"
    assert "mode" not in warnings[0]["extra"]  # mode 缺失（假值过滤约定）


async def test_mode_targeting_unregistered_graph_falls_back_with_warning(
    log_records: list[dict[str, Any]],
) -> None:
    """层②之「modes[mode] 指向未注册图名」：deep→ghost 未注册 → 经 modes[default_mode=fast]
    解析图名兜底（fast）+ WARNING 一次（∩ registry 交集语义，deep 行未注册时同此形）。"""
    spec = {"routing": {"default_mode": "fast", "modes": {"fast": "fast", "deep": "ghost"}}}
    signals, final = await _run(
        {"mode": "deep", "query": "x", "spec": spec}, config=_search_config()
    )

    assert final["answer_md"] == SYNTH_MOCK_ANSWER_MD
    warnings = _route_warnings(log_records)
    assert len(warnings) == 1
    assert "deep" in warnings[0]["message"] and "ghost" in warnings[0]["message"]
    assert DEFAULT_GRAPH in warnings[0]["message"]
    assert warnings[0]["extra"]["graph"] == "main"
    assert warnings[0]["extra"]["mode"] == "deep"


def test_route_maps_mode_to_non_identical_registered_graph() -> None:
    """targets 建模：mode 键与图名 value 分离——spec.routing 把 mode 映射到非同名已注册图
    时按映射走（不假设 mode==图名）。初值恒等仅是巧合；改映射图名属 ADR-012 扩展四步
    同批场景，此处锁建模语义。"""
    spec = {"routing": {"default_mode": "fast", "modes": {"fast": "fast", "deep": "fast"}}}
    assert route_by_mode({"mode": "deep", "spec": spec}) == "fast"
    assert route_by_mode({"mode": "fast", "spec": spec}) == "fast"


def test_route_by_mode_is_submillisecond_pure() -> None:
    """路由函数无 LLM、无 IO、亚毫秒（ARCH §4.0）：万次调用 < 0.5s（纯查表量级）。"""
    state: dict[str, Any] = {"mode": "fast", "spec": _ROUTING_SPEC}
    started = time.perf_counter()
    for _ in range(10_000):
        result = route_by_mode(state)
    elapsed = time.perf_counter() - started

    assert result == "fast"
    assert elapsed < 0.5


# ---- fast 子图接真面（web_search 调用面与 sources 契约）----


async def test_web_search_receives_time_range_passthrough_in_graph(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """time_range 透传（§4.1）：rewrite 假体产出 time_range 经扇出副本到 tavily 调用。"""
    from app.agent.nodes import fast_rewrite as rewrite_module

    class _Chain:
        async def ainvoke(self, prompt: Any, config: Any = None) -> dict[str, Any]:
            return {
                "queries": ["时效检索"],
                "query_type": "temporal",
                "answerable_from_knowledge": False,
                "time_range": "month",
                "memory_directive": None,
            }

    class _Model:
        def with_structured_output(self, schema: Any, *, method: str | None = None, **kw: Any) -> _Chain:
            return _Chain()

    registry = _FakeRegistry()
    monkeypatch.setattr(rewrite_module, "build_light_model", lambda mapping: _Model())
    await _run(
        {"mode": "fast", "query": "x", "spec": _ROUTING_SPEC},
        config=_search_config(registry),
    )
    assert ("时效检索", "tavily", "month") in registry.calls


async def test_sources_payload_matches_api_contract() -> None:
    """sources 信号 batch 字段对齐 api.md §7.2：ref_no 冻结 1..k、source_type=web、
    snapshot_available=false、source_id 占位（TurnRunner 以行 id 回写）。"""
    signals, _ = await _run(
        {"mode": "fast", "query": "x", "spec": _ROUTING_SPEC}, config=_search_config()
    )
    sources_signal = next(s for s in signals if s["type"] == "sources")

    assert sources_signal["total"] == len(FAKE_TAVILY_RESULTS)
    assert [item["ref_no"] for item in sources_signal["batch"]] == [1, 2]  # 首次出现即冻结
    for item in sources_signal["batch"]:
        assert item["source_type"] == "web"
        assert item["snapshot_available"] is False and item["kb_doc_id"] is None
        assert isinstance(item["source_id"], str) and item["source_id"]
        assert set(item) == {
            "source_id",
            "ref_no",
            "source_type",
            "title",
            "url",
            "snippet",
            "score",
            "snapshot_available",
            "kb_doc_id",
        }


# ---- deep 桩序列（B4 前保持）----


def _deep_expected() -> list[dict[str, Any]]:
    """api.md §7.4 深度模式主干（701-708 行）的现行展开（M2 批次 3：planner+research+
    reflect 接真——plan done 带 extra.subtopics、search running 带 extra.subagents、
    reflect 桩首判 sufficient → 回路退出发 reflect done（api.md §7.4:866「reflect
    done」帧，补搜回路循环语义由 test_deep_reflect.py 锁定）；supplement/guards/write
    仍为桩；派发桩零 task → 无 read/sources 后续帧）。

    M2 批次 1 起：plan running 归 TurnRunner 图前发布（同 fast rewrite 先例——§7.4
    序列的 stage(plan,running) 仍在，但发射源改为 TurnRunner，图内 plan 只发 done，
    避免双 running；本函数只覆盖图内信号面，TurnRunner 图前 running 由
    test_first_stage.py 锁定）。
    """
    return [
        {
            "type": "stage",
            "stage_key": "plan",
            "status": "done",
            "extra": {"subtopics": 2},  # api.md §7.4「stage(plan,done,extra.subtopics)」钉死形态
        },
        {
            "type": "stage",
            "stage_key": "search",
            "status": "running",  # api.md §7.4「stage(search,running,extra.subagents[3])」形态
            "extra": {
                "subagents": [
                    {"subtopic": "deep planner 桩期子课题一", "status": "pending"},  # §7.2 钉死键面（name 未钉键已移除）
                    {"subtopic": "deep planner 桩期子课题二", "status": "pending"},
                ]
            },
        },
        # reflect 桩首判 sufficient（gaps 空）→ 回路退出：仅 done 帧（§7.4:866 形态；
        # running 帧仅在进补搜轮时发射——test_deep_reflect 锁定）
        {"type": "stage", "stage_key": "reflect", "status": "done"},
        # writer 接真（批次 4）：入口 running(label=撰写第 1 节) → 分节标题出现推进
        # running(撰写第 2 节) → done(extra.sections=2)——api.md §7.4:867 形态；
        # token 走 messages 流域（custom 流零 token——signals.py:13-24 深桩期形态已废）
        {"type": "stage", "stage_key": "write", "status": "running", "label": "撰写第 1 节"},
        {"type": "stage", "stage_key": "write", "status": "running", "label": "撰写第 2 节"},
        {"type": "stage", "stage_key": "write", "status": "done", "extra": {"sections": 2}},
    ]


# ---- M7 批次 2 单元④：fast file_gen 节点 + synthesis 出口条件边（REQ-075/ADR-024）----


def test_fast_graph_mounts_file_gen_after_synthesis() -> None:
    """synthesis 出口条件边第二目标：file_gen 节点在图、synthesis 出边目标恰
    {file_gen, __end__}（原 add_edge("synthesis", END) 直边被条件边替换）；节点名
    file_gen 不触 code_exec 哨兵（never_mounts 哨兵测试独立在位）。"""
    from app.agent.graphs.fast import build_fast_graph

    graph = build_fast_graph()
    nodes = set(graph.get_graph().nodes)
    assert "file_gen" in nodes
    conditional_targets = {
        edge.target for edge in graph.get_graph().edges if edge.source == "synthesis"
    }
    assert {"file_gen", "__end__"} <= conditional_targets


def test_route_after_synthesis_default_off_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G3 缺省关=分支不可达现状逐字节（总闸开=现状逐字节——api.md §7.4 v1.64/65
    「前置四开关」第一开关 .env SANDBOX_ENABLED 在位）：spec.file_gen 节缺失 /
    fast_enabled=false / needs_file_gen 非 True → 一律 END（现状 synthesis→END
    直边行为）；其余三条件齐备 → "file_gen"。"""
    from app.agent.graphs.fast import route_after_synthesis
    from app.core.config import sandbox_settings

    monkeypatch.setattr(sandbox_settings, "enabled", True)  # 总闸开=现状逐字节
    assert route_after_synthesis({"spec": {}}, None) == "__end__"  # 节缺失（缺省）
    assert (
        route_after_synthesis(
            {"spec": {"file_gen": {"fast_enabled": False}}, "needs_file_gen": True}, None
        )
        == "__end__"
    )
    assert (
        route_after_synthesis({"spec": {"file_gen": {"fast_enabled": True}}}, None)
        == "__end__"
    )  # 信号缺
    assert (
        route_after_synthesis(
            {"spec": {"file_gen": {"fast_enabled": True}}, "needs_file_gen": False}, None
        )
        == "__end__"
    )
    assert (
        route_after_synthesis(
            {"spec": {"file_gen": {"fast_enabled": True}}, "needs_file_gen": True}, None
        )
        == "file_gen"
    )


def test_route_after_synthesis_shadow_gate_blocks_enforce(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OQ-66 灰度次序闸门（评审修复轮 P1-3）：shadow=true=落痕标定期——即便
    fast_enabled 翻开、意图信号在场也 END（零 stage 帧/零沙箱/零 LLM；api.md
    §7.4 v1.63 钉字 + nacos-config §3 v1.72；seed 缺省 shadow=true——用户先翻
    fast_enabled 而 shadow 未翻时保持零行为）；shadow=false 显式翻键才 enforce。
    总闸开（前置四开关第一开关在位）下本闸语义零变更。"""
    from app.agent.graphs.fast import route_after_synthesis
    from app.core.config import sandbox_settings

    monkeypatch.setattr(sandbox_settings, "enabled", True)
    shadowed = {"file_gen": {"fast_enabled": True, "shadow": True}}
    assert (
        route_after_synthesis({**{"spec": shadowed}, "needs_file_gen": True}, None)
        == "__end__"
    )
    enforce = {"file_gen": {"fast_enabled": True, "shadow": False}}
    assert (
        route_after_synthesis({**{"spec": enforce}, "needs_file_gen": True}, None)
        == "file_gen"
    )


def test_route_after_synthesis_master_switch_blocks_enforce(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """终审 #3（api.md §7.4:1156 前置四开关第一开关）：.env SANDBOX_ENABLED=false
    （连接总闸关）→ END——即便 fast_enabled/shadow/needs_file_gen 三条件全齐备
    （对标 deep code_exec 路由级三条件相与先例 code_exec.py:244 is_code_exec_enabled
    /deep_guards.route_guards:181；总闸关=零 stage 帧零 LLM 零沙箱——轮结构性到不了
    file_gen）；总闸开 → 原判定（现状逐字节）。"""
    from app.agent.graphs.fast import route_after_synthesis
    from app.core.config import sandbox_settings

    all_on = {"file_gen": {"fast_enabled": True, "shadow": False}}
    state = {**{"spec": all_on}, "needs_file_gen": True}

    monkeypatch.setattr(sandbox_settings, "enabled", False)
    assert route_after_synthesis(state, None) == "__end__"

    monkeypatch.setattr(sandbox_settings, "enabled", True)
    assert route_after_synthesis(state, None) == "file_gen"


def test_emit_stage_docstring_stage_key_enum_covers_file_gen() -> None:
    """终审 #7：emit_stage docstring stage_key 枚举与 api.md §7.2 stage 枚举同步
    （M7 批次 2 +file_gen——修前 docstring 停留七值缺 file_gen）。枚举集锁死防
    后续 stage_key 漂移。"""
    from app.agent.graphs.signals import emit_stage

    docstring = emit_stage.__doc__ or ""
    for stage_key in (
        "rewrite",
        "search",
        "read",
        "reflect",
        "plan",
        "write",
        "code_exec",
        "file_gen",
    ):
        assert stage_key in docstring, f"emit_stage docstring stage_key 枚举缺 {stage_key}"


async def test_fast_graph_default_off_zero_behavior(
    monkeypatch: pytest.MonkeyPatch, recwarn: pytest.WarningsRecorder
) -> None:
    """图级缺省关零行为（A61 缺省态零漂移）：spec 无 file_gen 节 → 现状序列
    rewrite→…→synthesis→END，file_gen 假体零调用；needs_file_gen 信号在而灰度键
    关 → 同样零调用（G3 单键回退面）。终审 #6：三桩假体签名 config 须按 langgraph
    1.2.19 警告指引合规（RunnableConfig | None）——图编译期零 config 形态
    deprecation UserWarning（回归锁：add_node 对 config: Any 逐节点告警）。"""
    from app.agent.graphs import fast as fast_module
    from app.core.config import sandbox_settings

    monkeypatch.setattr(sandbox_settings, "enabled", True)  # 总闸开=现状逐字节
    calls: dict[str, int] = {"file_gen": 0, "synthesis": 0}

    async def fake_rewrite(
        state: Any, config: RunnableConfig | None = None
    ) -> dict[str, Any]:
        return {
            "rewritten_queries": ["q1"],
            "query_type": "other",
            "search_strategy": "direct",  # 直达 synthesis（免检索段，序列最短）
        }

    async def fake_synthesis(
        state: Any, config: RunnableConfig | None = None
    ) -> dict[str, Any]:
        calls["synthesis"] += 1
        return {"answer_md": "ok"}

    async def fake_file_gen(
        state: Any, config: RunnableConfig | None = None
    ) -> dict[str, Any]:
        calls["file_gen"] += 1
        return {"file_gen_artifacts": [], "file_gen_error": "x", "errors": []}

    monkeypatch.setattr(fast_module, "rewrite", fake_rewrite)
    monkeypatch.setattr(fast_module, "synthesis", fake_synthesis)
    monkeypatch.setattr(fast_module, "file_gen", fake_file_gen)

    monkeypatch.setattr(fast_module, "rewrite", fake_rewrite)
    monkeypatch.setattr(fast_module, "synthesis", fake_synthesis)
    monkeypatch.setattr(fast_module, "file_gen", fake_file_gen)

    base_state: dict[str, Any] = {
        "query": "测试问题",
        "query_lang": "zh",
        "needs_file_gen": True,  # 信号在——灰度键缺省关下同样不可达
    }
    graph = fast_module.build_fast_graph()
    result = await graph.ainvoke({**base_state, "spec": {}})
    assert calls == {"file_gen": 0, "synthesis": 1}
    assert result["answer_md"] == "ok"

    # 灰度开 + 信号在 → file_gen 恰一次（synthesis 之后）
    calls["file_gen"] = 0
    graph_on = fast_module.build_fast_graph()
    await graph_on.ainvoke(
        {**base_state, "spec": {"file_gen": {"fast_enabled": True}}}
    )
    assert calls["file_gen"] == 1

    # 终审 #6 回归锁：本测试两次图编译（monkeypatch 假体接线）零 config 形态
    # deprecation 告警（langgraph 1.2.19 对 add_node config: Any 逐节点 UserWarning
    # ——HEAD=1 条→M7 树=3 条，签名合规化后归零；产品函数签名不在此断言面）
    config_warnings = [
        warning
        for warning in recwarn
        if "should be typed as 'RunnableConfig'" in str(warning.message)
    ]
    assert config_warnings == []
