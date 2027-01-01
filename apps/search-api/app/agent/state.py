"""Agent State 定义（B3 第 0 步：主图投影薄壳 + FastState/DeepState 子图态——ARCH §4.0/§4.1/§4.2）。

主图壳 state 为投影薄壳（ADR-012 / R14①）：输入侧声明子图所需字段的**同名投影**
（TurnRunner 注入全量 FastState 输入 → 经 LangGraph input schema 映射进入子图），
输出侧声明产出键的同名回填（子图节点更新经顶层 updates 合并回 TurnRunner）。
字段增删必须同步状态契约测试（test/unit/test_stub_graphs.py 的 R14① 投影锁死）。

**M5 批次 2a（ADR-M3，memory-data-model.md §10）**：两 state 增 `messages`
（`add_messages` reducer——checkpointer 短期记忆通道，thread_id=threads.id 跨轮持久）
与 `summary`（running summary，summarize 节点产出）；`history`/`history_recall`
两键**删除**（MQ-2 硬约束：TurnRunner 手工 history 注入下线，不得并存两套短期记忆
机制；消费面迁移见 nodes/summarize.py + agent/memory/short_memory.py）。MainState.errors/
degraded 改普通类型（原 Annotated[add]/or_）：checkpointer 挂根图后 MainState 全通道
跨轮持久，add/or_ 通道无法经输入重置、会把前轮 errors/degraded 带入后轮（merge_dedupe
`_has_real_source_failure(errors)` 等图内判据会被陈旧条目误触发）——普通 LastValue
通道由 TurnRunner 每轮 initial_state 显式重置，轮内语义不变（每轮子图恰一次回填写，
TurnRunner final_state 读 updates 帧不受影响）。`parent_block` 为 REQ-017 父轮上下文
块的新载体键（原经 history_recall 末行搭车——history 通道下线后独立成键；装配仍在
TurnRunner 侧：父轮摘要块+URL 表的 DB 短事务与脱敏属 TurnRunner 装配面，契约依据
api.md §2.4 v1.28 / ARCH v1.68/v1.70「TurnRunner 装配」）。

节点纯函数：只返回增量 dict，持久化由 TurnRunner 消费事件流完成，图内零 DB/EventBus。
"""

from operator import add, or_
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field, field_validator

#: rewrite/planner 顺带分类的 7+1 枚举（other 兜底；nacos-config.md §3 common.type_rules
#: v1.27 +navigational——**必须与 `nodes/fast_rewrite.QueryType` 逐字一致**，
#: 单测 test_stub_graphs 锁双源（deep.planner 判导航型仍输出 factoid，故 state 注解
#: 的 8 值面不改变 deep 行为）
QueryType = Literal[
    "factoid",
    "list",
    "comparison",
    "multi_facet",
    "temporal",
    "how_to",
    "navigational",
    "other",
]

#: 时效信号（rewrite/planner 产出，透传 Tavily time_range）
TimeRange = Literal["day", "week", "month", "year"] | None

#: 检索策略四值（v1.44 B9 三值 / v1.51 +recall——与 `nodes/fast_rewrite.SearchStrategy`
#: 逐字一致，test_stub_graphs 锁双源；决策模型题面 search_strategy choice options 同源）
SearchStrategy = Literal["direct", "verify", "web", "recall"]

#: 历史窗口条目（ADR-M3：messages 沉淀头 {q, a_head≤500 chars}——short_memory.
#: history_window_from_messages 产出；原 ARCH §6.5 SQL 行集 {q, a_head≤200} 形态已随
#: history 注入下线废除，Q:/A: 渲染形态不变）
HistoryItem = dict[str, str]

#: 检索候选条目（web_search/kb_search 产出：{url,title,snippet,score,origin,kb_doc_id?,chunk_id?}）
Candidate = dict[str, Any]

#: 显式「记住…」指令 category 枚举（memory-api.md §3.1：缺省 fact——与
#: schemas.memory.MemoryCategory 同域；本地声明防 agent→schemas 依赖边，双源由
#: test_memory_directive 锁定一致性）
MemoryDirectiveCategory = Literal["style", "source", "language", "region", "interest", "fact", "other"]


#: 显式记忆指令 text 长度门（memory-api.md §3.1 明文：text ≤500 字符，超长作废并 WARN、
#: 不影响 query 改写主输出）。单一事实源：service 层 `save_explicit` 长度门 + query 侧
#: 确定性作废判定（`agent.memory.explicit_directive`）同源消费。
EXPLICIT_DIRECTIVE_MAX_CHARS: int = 500


class MemoryDirective(BaseModel):
    """显式「记住…」指令（memory-api.md §3.1 P0 热路径——rewrite/planner 结构化输出
    增量字段的载体形态）。

    - `action` P0 只有 "save"（缺省 save——旧提示词省略 action 仍合法，灰度安全）；
    - `category` 缺省 `fact`；
    - `text` **schema 面不设长度上限**（仅非空白约束）——500 字符长度门全权归
      memory_service.save_explicit（skipped_long：作废并 WARN、不影响 query 改写
      主输出，memory-api.md §3.1 逐字）。P1① 双评审修复轮：原 schema 侧 max_length
      =500 会使超长指令拖垮整个结构化输出（修复回喂多一轮 LLM/机制兜底伤及 queries
      主输出），与「不影响主输出」契约直接冲突，故长度门单点收口 service 层；
    - **字符串兼容（mode="before" 校验器）**：旧提示词（v1.1~v1.57 期字符串形态
      `memory_directive: "记住：…"`）+ 新代码 = 指令仍被承接（coerce 成
      `{"action":"save","text":<原串>}`，category 缺省 fact）——Nacos 运行态旧值
      不强制重发即兼容（灰度安全，沿 search_strategy v1.20 先例）。

    写入纪律（契约 §3.1/§7 来源白名单）：该字段只承载**用户 query/线程消息**内的显式
    记忆指令——rewrite/planner 输入物理不含网页/KB 内容（白名单红线），service 层
    save_explicit 落 PII 门与精确去重。
    """

    action: Literal["save"] = "save"
    text: str = Field(min_length=1)  # 长度门归 service skipped_long（P1①——schema 不设上限）
    category: MemoryDirectiveCategory = "fact"

    @field_validator("text", mode="after")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("memory_directive.text 不得为空白")
        return stripped

    @field_validator("action", "category", mode="before")
    @classmethod
    def _normalize_enum_strings(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


def coerce_memory_directive(raw: Any) -> Any:
    """memory_directive 字段归一（RewriteOutput/PlannerOutput 的 before 校验入口）。

    - None → None（常态——绝大多数轮次零产出）；
    - dict/Mapping → 原样（交 MemoryDirective 校验）；
    - **str → {"action": "save", "text": <strip 后原串>}**（旧提示词字符串形态兼容；
      空白串→ None 视同无指令）；
    - 其余类型原样（交 pydantic 拒收进修复回喂）。
    """
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        return {"action": "save", "text": stripped}
    return raw


class MainState(TypedDict, total=False):
    """主图壳投影薄壳（ARCH §4.0）——路由键 + 子图输入投影 + 产出同名回填。

    - `mode`：路由键（api.md 枚举 fast|deep，API 边界已拦非法值不达图内）；
    - `spec`：轮内 Agent Spec 快照（TurnRunner 发起时捕获注入，OQ-11 同源）——
      route_by_mode 读其 `routing` 节分发，子图内读全节参数（超时/预算/映射）；
    - 输入投影键与 FastState/DeepState 输入字段同构（TurnRunner 注入面）；
    - 产出键（answer_md 等）经顶层 updates 同名回填，TurnRunner 落库。
    """

    # 路由（route_by_mode 消费；api.md §2.1 v1.66 枚举三值 fast|deep|travel——
    # travel 关闸期 API 边界 400001 不达图内，G3 现状零变化）
    mode: str
    spec: dict[str, Any]
    # 子图输入投影（FastState/DeepState 输入字段同构）
    turn_id: str
    thread_id: str
    user_id: str
    query: str
    chat_model_key: str
    # ADR-M3 短期记忆（批次 2a）：checkpointer 持久通道——thread_id=threads.id 跨轮
    # 存活；TurnRunner 每轮注入 [HumanMessage(query)]（resume 轮不重复注入），终态
    # AIMessage(answer_head≤500) 沉淀（TurnRunner aupdate_state）；summarize 节点
    # 压缩旧消息（RemoveMessage）+ running summary。
    messages: Annotated[list[AnyMessage], add_messages]
    summary: str  # running summary（summarize 节点产出；跨轮持久、每轮零重置）
    parent_turn_id: str  # REQ-017：深度报告后的 fast 追问自动挂（api.md §2.4）——
    #                     父轮上下文消费面判定键（synthesis {{history_block}} 渲染条件
    #                     扩容「recall ∨ parented」）；仅 parented fast 轮注入，缺省零波及
    parent_sources: list[Candidate]  # REQ-017：父轮 sources URL 表（引用映射供给面——
    #                                synthesis 编入 [N+1..] 可引用来源、命中才复用）
    parent_block: str  # REQ-017：父轮上下文块（摘要+URL 表，TurnRunner 装配+脱敏后注入；
    #                   原 history_recall 末行搭车通道已随 ADR-M3 下线——本键独立承载）
    images: list[str]
    # M4 批次 3（REQ-025）：附图转写**成品块**（注入链——过滤/转义/包裹——已在
    # TurnRunner 前置步骤完成，state 值即图侧所见，节点零处理）；仅附图且转写成功
    # 非空注入（无图轮键不存在=G3 逐字节）
    vision_note: str
    # M5 批次 2b（memory-api.md §2 注入路径——TurnRunner 图启动前 pack_injection，
    # R14② 三 state 同名投影）：memory_hints=rewrite/planner 通道（source/language/
    # region 类→查询改写语境）；memory_block=synthesis/writer 通道（style/interest/
    # fact 类→prompt 注入，<memory_context> 半信任包裹由 pack_injection 成品承载）。
    # 门控（§0a/§2）：incognito=true 整段跳过（不 embed 不检索）、memory_enabled=false
    # 跳过、store 空/无命中=空值注入（提示词渲染空串=现状逐字节）。逐轮重置归
    # TurnRunner initial_state（MainState 跨轮持久通道——防前轮记忆块泄漏进后轮）。
    memory_hints: list[str]
    memory_block: str
    # M5 盘点全量注入 sidecar（memory-api.md §2 v1.13 / ARCH v1.118；图前候选期
    # TurnRunner 写入、synthesis 入口按 search_strategy=recall 换入；R14② 三态同名
    # 投影 + 逐轮重置防 checkpointer 残留）。空=无候选/功能关（现状逐字节）
    memory_inventory_block: str
    memory_inventory_hits: list[dict[str, Any]]
    # M5 批次 2b（memory-api.md §3.1 显式「记住…」通道——rewrite/planner 产出，
    # TurnRunner 消费调 save_explicit）：节点仅 LLM 成功路径且模型产出指令时写键
    # （None=常态零产出）；TurnRunner 每 initial_state 重置 None（防跨轮残留）。
    # P0 热路径：毫秒级同步写、不占 SSE 时序（无新事件，反馈走 done.memory_saved）。
    memory_directive: dict[str, Any] | None
    query_lang: Literal["zh", "en"]
    # 子图产出回填（顶层 updates 同名键合并）
    answer_md: str
    query_type: QueryType
    answerable_from_knowledge: bool
    search_strategy: SearchStrategy  # v1.51 四值（与 fast_rewrite.SearchStrategy 逐字一致）
    kb_route: str  # B19：kb_route 三档投影（与 FastState 同名回填——search_fanout 路由消费）
    correction_round: int  # B19：纠错轮帽标记投影（与 FastState 同名回填；每轮 TurnRunner 重置 0）
    # B22 HITL 审批门（v1.83 §4.1——门节点产出/阶段 2 恢复输入，R14① 投影同步）：
    approval_choice: str  # 阶段 2 输入（TurnRunner 注入）：kb_only|web_only|both|custom
    approval_note: str  # 阶段 2 输入（评审 F1/F4）：审批补充指令（R35 sanitize 后）——synthesis 用户角色消费
    kb_gate_action: str  # 门节点判定动作：await|web_only|hybrid|pure_kb（REQ-073 四叉；route_after_gate 消费）
    kb_gate_verdict: str  # 门判定面：has_hit|no_hit（extra.hitl + turn_approvals 投影源）
    kb_gate_subqueries: list[dict[str, Any]]  # hits_summary：[{query_index, top_k_count, top1_score?, top1_vector_sim?}]
    kb_gate_previews: list[dict[str, Any]]  # 预览物化 ≤preview_count 条（§7.2 previews 形态）
    kb_gate_payload: dict[str, Any] | None  # 阶段 2 恢复载荷（schema_version+kb_candidates，no_hit 轮 None）
    kb_gate_audit: dict[str, Any] | None  # v1.24 审计形态（shadow/no_hit 行 gate_payload 持久化源——为 extra.hitl 判定帧的超集〔+schema_version/form/mode/noise_floor〕）
    kb_gate_ms: int  # 门段耗时（timing 观测面——extra.hitl.gate_ms 同源）
    # HITL 手动重选（v1.46——请求显式携带，TurnRunner 进程内捕获注入；与 B22 审批面
    # 互斥并存：override 轮门判定被跳过、approval_choice 恒缺席零两阶段通道）：
    hitl_scope_override: str  # kb_only|web_only|both（api.md §2.1 v1.46——门跳过+范围直跑）
    hitl_reselect_of: str  # 审计回带传输键（仅输入投影零逻辑消费——extra.hitl.reselect_of 源）
    time_range: TimeRange
    rewritten_queries: list[str]
    candidates: list[Candidate]
    images_raw: list[dict[str, Any]]
    fused: list[Candidate]
    # deep 产出回填（M2 批次 1 投影扩展 R14①：类型逐键对齐 DeepState——planner/research/
    # reflect/writer 产出，B4 起逐节点消费；deep 扇出 reducer 留批次 2 research 接入时再定）
    subtopics: list[str]
    outline: list[dict[str, Any]]  # [{section, intent}] 报告章节骨架
    # M4 批次 1 段 2（REQ-023 code_exec——planner 信号与执行产出，R14① 投影同步：
    # 类型逐键对齐 DeepState 同名键）：
    needs_code_exec: bool
    code_exec_summary: str
    code_exec_artifacts: list[dict[str, Any]]
    # M7 批次 2（REQ-075 file_gen——rewrite 信号与 file_gen 节点产出，与 FastState
    # 同名投影；批次 3 起 rewrite 产出 needs_file_gen/file_kind——fast_rewrite
    # `_apply_file_gen_signal`，needs=false 零键）：
    needs_file_gen: bool
    file_kind: str  # 开放字符串提示（≤32 软校验；真实校验后置收集层，OQ-74）
    file_gen_artifacts: list[dict[str, Any]]  # 登记行字典（register 返回形态）
    file_gen_error: str  # 七值子因 slug（成功=""；done 无 artifacts 的判定源）
    subagent_reports: list[dict[str, Any]]
    visited_urls: list[str]
    searched_queries: list[str]
    snapshots: list[dict[str, Any]]  # [{url, object_key, size}]
    collected_sources: list[Candidate]
    reflect_round: int
    gaps: list[dict[str, Any]]  # [{gap, query, origin: "web"|"kb"}]
    report_md: str
    usage_total: int
    degraded_reason: str | None  # "timeout" | "budget" | "source_failure"（api.md §7.2 枚举）
    # travel 产出回填（travel 批次 2 第一段——TravelState 产出同名回填 R14①；真件：
    # intake 真件批次 2 后半/专家·统筹·冲突批次 4/双门+端点批次 5，桩轮只写四键+answer_md）
    travel_brief: dict[str, Any]  # travel_intake 产出 brief（批次 2 桩=齐备直通空壳；
    #                              真件形态=turn_intakes 行投影，批次 5 落库；批次 5
    #                              落库形态须携带 registry_version 键——ARCH §4.4
    #                              「字段注册表版本化随 Nacos（brief 携带 registry_
    #                              version）」+ api.md intake_requested 必带键，显式
    #                              登记防批次 5 遗漏）
    travel_domain_cards: list[dict[str, Any]]  # travel_orchestrate 四域卡片（批次 4 真件）
    travel_conflicts: list[dict[str, Any]]  # conflict_check 产出（批次 4 冲突引擎）
    travel_fixed: int  # conflict_resolve 回路 auto-fix 修复处数（stage(conflict,done).extra.fixed 同源）
    # travel 批次 4 真件扩三键（钉定书 §四/§五/§八——route_after_conflict 回路计数面/
    # TripPlan 汇总载体/登记行旁路捕获源；test_stub_graphs 增量
    # 锁双面投影）
    travel_plan: dict[str, Any]  # travel_orchestrate 汇总 TripPlan.model_dump（snake dict）
    travel_conflict_round: int  # conflict_check 入口 +1 回路计数（route_after_conflict 判据）
    travel_artifacts: list[dict[str, Any]]  # travel_writer trip 登记行（TurnRunner 旁路捕获→done.artifacts，file_gen 同款惯例）
    # travel 批次 5 双门产出同名回填（R14① 与 TravelState 同名投影——语义见 TravelState
    # 批次 5 块注；输入键 approval_choice/approval_note 复用上方 B22 既有声明）
    intake_action: str  # intake 门挂起信号（TurnRunner final_state 消费）
    intake_requested: dict[str, Any]  # intake_requested 帧载荷（TurnRunner 发布源）
    intake_resume: dict[str, Any]  # 复检输入（TurnRunner resume 注入投影）
    intake_wrapup: bool  # 缺目的地收尾信号（route_after_intake END 臂判据）
    trip_gate_payload: dict[str, Any] | None  # trip_approval 门载荷（open_approval 写入源）
    trip_gate_verdict: str  # 门触发源留痕（verdict 列）
    selection: str  # 阶段 2 输入投影（TurnRunner resume 注入）
    # 横切（批次 2a ADR-M3 落型：**MainState 侧改普通类型**——checkpointer 挂根图后
    # 全通道跨轮持久，add/or_ 无法经输入重置，前轮 errors/degraded 会污染后轮图内判据
    # （merge_dedupe _has_real_source_failure 等）与 done.diagnostics 聚合；普通
    # LastValue 通道由 TurnRunner 每轮 initial_state 重置 []/False，轮内语义不变：
    # 每轮子图恰一次终态回填写、TurnRunner final_state 读 updates 帧不受影响。
    # FastState/DeepState 侧保留 add/or_——Send 扇出并行副本合流发生在**子图内**，
    # 子图通道随任务级 namespace 每轮新建、无跨轮持久面）
    errors: list[dict[str, Any]]
    degraded: bool
    # safety（B13 主图壳 pre_route：safety_check 节点产出——Layer 1 专属；子图 state
    # 不加——Layer 2 拦截与 Layer 1 reject 均走 ContentRejectedError 异常，由
    # TurnRunner 收束 403002，不经 state——拒绝语义全在异常通道，无 state 消费面）：
    # - safety_category/safety_action：脱敏轮标注（safety_check._sanitize_update 写入，
    #   query 同帧覆写为脱敏文本；pass 直通零更新、reject 走异常不落 state）。
    safety_category: Literal["danger", "profanity", "privacy", "politics", "pii", "none"]
    safety_action: Literal["sanitize"]


class FastState(TypedDict, total=False):
    """fast 模式子图态（ARCH §4.1 全字段；B3 起逐节点实装）。

    - `candidates` 用 `Annotated[list, add]` reducer：web_search/kb_search 经 Send
      扇出的并行副本各自增量写入，superstep 末合并（列表拼接）；
    - `query_lang` 已由 TurnRunner 前置纯代码判定（OQ-2，改写不改判）；
    - `spec` 为轮内快照（OQ-11）——节点参数（type_query_map/max_answer_chars/
      超时/重试）一律读快照，不触 Nacos 实时态。
    """

    # 输入（TurnRunner 注入）
    turn_id: str
    thread_id: str
    user_id: str
    query: str
    mode: Literal["fast"]
    chat_model_key: str  # qwen | glm | deepseek（快照内解析 LiteLLM 别名；M4 视觉轮 vision）
    # ADR-M3（批次 2a）：messages/summary 与 MainState 同名投影（R14②）——见 MainState 注
    messages: Annotated[list[AnyMessage], add_messages]
    summary: str
    parent_turn_id: str  # REQ-017：父轮上下文消费面判定键（synthesis {{history_block}}
    #                     渲染条件「recall ∨ parented」）；仅 parented fast 轮注入
    parent_sources: list[Candidate]  # REQ-017：父轮 sources URL 表（引用映射供给面）
    parent_block: str  # REQ-017：父轮上下文块（TurnRunner 装配；原 history_recall 搭车通道下线）
    images: list[str]  # M4 批次 3：附图走 vision_note 文字通道（REQ-025），本键恒空
    # M4 批次 3（REQ-025）：附图转写**成品块**（注入链已在 TurnRunner 前置步骤完成，
    # state 值即图侧所见，节点零处理）；仅附图且转写成功非空注入（无图轮键不存在=G3）
    vision_note: str
    # M5 批次 2b：与 MainState 同名投影（R14②——语义见 MainState 注）
    memory_hints: list[str]
    memory_block: str
    memory_inventory_block: str  # 盘点全量注入 sidecar（v1.118；语义见 MainState 注）
    memory_inventory_hits: list[dict[str, Any]]
    memory_directive: dict[str, Any] | None  # rewrite 产出（save_explicit 消费面）
    spec: dict[str, Any]
    query_lang: Literal["zh", "en"]
    # rewrite 产出（light 模型结构化输出，S14/S15）
    query_type: QueryType
    answerable_from_knowledge: bool
    search_strategy: SearchStrategy  # v1.44 B9② 三值 + v1.51 recall 第四值：direct/recall 条件边 + synthesis 变体消费（缺省/非法=web）
    kb_route: str  # B19：kb_route 三档（kb_only|kb_first|hybrid——缺省/非法/两兜底一律 route.default〔初值 hybrid〕，search_fanout 消费；SSE 留痕 stage(rewrite,done).extra.kb_route 键可省）
    correction_round: int  # B19 纠错轮帽标记（0=首趟；≥1=纠错第二趟——fuse_rerank 后条件边 Send 回边注入 + rewrite 落 state 持久化轮帽）
    # B22 HITL 审批门（v1.83 §4.1——门节点产出/阶段 2 恢复输入，与 MainState 同名投影）：
    approval_choice: str  # 阶段 2 输入（TurnRunner 注入）：kb_only|web_only|both|custom
    approval_note: str  # 阶段 2 输入（评审 F1/F4）：审批补充指令（R35 sanitize 后）——synthesis 用户角色消费
    kb_gate_action: str  # 门节点判定动作：await|web_only|hybrid|pure_kb（REQ-073 四叉；route_after_gate 消费）
    kb_gate_verdict: str  # 门判定面：has_hit|no_hit
    kb_gate_subqueries: list[dict[str, Any]]
    kb_gate_previews: list[dict[str, Any]]
    kb_gate_payload: dict[str, Any] | None
    kb_gate_audit: dict[str, Any] | None  # v1.24 审计形态（TurnRunner 审计行 gate_payload 源）
    kb_gate_ms: int
    # HITL 手动重选（v1.46——与 MainState/FastState 同名投影 R14①；请求显式携带，
    # TurnRunner 进程内捕获注入，缺键零改动 G3）：
    hitl_scope_override: str  # kb_only|web_only|both（search_fanout 在 recall/armed 之前分流）
    hitl_reselect_of: str  # 审计回带传输键（rewrite 留痕帧 extra.hitl.reselect_of 源）
    time_range: TimeRange
    rewritten_queries: list[str]
    # 检索产出（Send 扇出并行写入 → merge_dedupe 消费）
    candidates: Annotated[list[Candidate], add]
    images_raw: list[dict[str, Any]]  # A6：候选图片投影（merge_dedupe 填充——候选附带 img_src 保归并序在前、query_images 池殿后；fuse_rerank 选图消费，ARCH §4.1 images_raw 行）
    fused: list[Candidate]
    # M7 批次 2（REQ-075 file_gen——rewrite 信号与 file_gen 节点产出；批次 3 起
    # rewrite 产出 needs_file_gen/file_kind——fast_rewrite `_apply_file_gen_signal`，
    # needs=false 零键 G3）
    needs_file_gen: bool
    file_kind: str  # 开放字符串提示（≤32 软校验；真实校验后置收集层，OQ-74）
    file_gen_artifacts: list[dict[str, Any]]  # 登记行字典（register 返回形态）
    file_gen_error: str  # 七值子因 slug（成功=""；done 无 artifacts 的判定源）
    # 综合产出
    answer_md: str
    # 横切（reducer 承接 Send 扇出并行副本：errors 追加、degraded 逻辑或）
    errors: Annotated[list[dict[str, Any]], add]
    degraded: Annotated[bool, or_]


class DeepState(TypedDict, total=False):
    """deep 模式子图态（ARCH §4.2 骨架占位，B4 填 deepagents 子代理实装）。

    输入字段与 FastState 同构（mode="deep"；query_lang 同为 TurnRunner 注入）；
    产出字段按 §4.2 预声明（planner/research/reflect/writer 逐节点实装时消费）。
    B2 桩节点仅写 `answer_md`（TurnRunner 终态落库统一读该键）。
    """

    # 输入（与 FastState 同构）
    turn_id: str
    thread_id: str
    user_id: str
    query: str
    mode: Literal["deep"]
    chat_model_key: str
    # ADR-M3（批次 2a）：messages/summary 与 MainState 同名投影（R14②）——deep 轮
    # planner 经 short_memory 窗口消费（指代消解），沉淀/压缩机制与 fast 共用
    messages: Annotated[list[AnyMessage], add_messages]
    summary: str
    parent_turn_id: str  # REQ-017 声明保「输入字段同构」（parented 只挂 fast 轮——§2.4；
    #                     deep 轮结构性无父轮注入，deep 零消费）
    parent_sources: list[Candidate]  # REQ-017 声明保「输入字段同构」（deep 零消费，同上）
    parent_block: str  # REQ-017 声明保「输入字段同构」（deep 零消费，同上）
    images: list[str]  # M4 批次 3：附图走 vision_note 文字通道（REQ-025），本键恒空
    # M4 批次 3（REQ-025）：附图转写**成品块**（deep=planner 占位符通道/writer 消息层
    # 尾附消费——注入链已在 TurnRunner 前置步骤完成）；仅附图且转写成功非空注入
    vision_note: str
    # M5 批次 2b：与 MainState 同名投影（R14②——语义见 MainState 注）
    memory_hints: list[str]
    memory_block: str
    memory_inventory_block: str  # 盘点全量注入 sidecar（v1.118；语义见 MainState 注）
    memory_inventory_hits: list[dict[str, Any]]
    memory_directive: dict[str, Any] | None  # planner 产出（save_explicit 消费面）
    spec: dict[str, Any]
    query_lang: Literal["zh", "en"]
    # planner 产出（强模型结构化输出，B4）
    query_type: QueryType
    time_range: TimeRange
    subtopics: list[str]
    outline: list[dict[str, Any]]  # [{section, intent}] 报告章节骨架
    # M4 批次 1 段 2（REQ-023 code_exec——planner 信号与执行产出，R14① 投影同步）：
    needs_code_exec: bool  # planner 第七字段信号（双开关门条件边消费——api.md §7.4 v1.42）
    code_exec_summary: str  # 执行结果摘要块（writer {{code_exec_block}} 注入位；失败/未执行恒空串）
    code_exec_artifacts: list[dict[str, Any]]  # 产物登记清单 [{artifact_id, filename, rel_path, ...}]
    # M7 批次 2（REQ-075 file_gen——planner 并列信号与 file_gen 节点产出，OQ-55；
    # 与 FastState/MainState 同名投影，语义见 MainState 注）：
    needs_file_gen: bool  # planner 并列信号（deep_enabled ∧ 本字段 → finalize 条件边消费）
    file_kind: str  # 开放字符串提示（≤32 小写归一软校验；真实校验后置收集层，OQ-74）
    file_gen_artifacts: list[dict[str, Any]]  # 登记行字典（register 返回形态）
    file_gen_error: str  # 七值子因 slug（成功=""；done 无 artifacts 的判定源）
    # B22 批次 4（deep 门独立灰度——与 MainState/FastState 同名投影，R14①）：
    approval_choice: str  # 阶段 2 输入（TurnRunner 注入）：kb_only|web_only|both|custom
    approval_note: str  # 阶段 2 输入（评审 F1/F4）：审批补充指令（R35 sanitize 后）
    kb_gate_action: str  # deep 门节点判定动作：await|web_only|hybrid|pure_kb（REQ-073 三段置信带；deep_route_after_gate 消费）
    kb_gate_verdict: str  # 门判定面：has_hit|no_hit（extra.hitl + turn_approvals 投影源）
    kb_gate_subqueries: list[dict[str, Any]]  # hits_summary：[{query_index, top_k_count, top1_score?, top1_vector_sim?}]
    kb_gate_previews: list[dict[str, Any]]  # 预览物化 ≤preview_count 条（§7.2 previews 形态）
    kb_gate_payload: dict[str, Any] | None  # 阶段 2 恢复载荷（含 planner 键——R30 兼容扩展）
    kb_gate_audit: dict[str, Any] | None  # v1.24 审计形态（mode="deep"；shadow/no_hit 行 gate_payload 源）
    kb_gate_ms: int  # 门段耗时（timing 观测面——extra.hitl.gate_ms 同源）
    # HITL 手动重选（v1.46——与 MainState/FastState 同名投影 R14①；deep_route_after_
    # planner 在 armed 判定之前分流 + resolve_tool_scope 桩化 + planner 留痕帧源）：
    hitl_scope_override: str  # kb_only|web_only|both（门跳过=armed 之前直达 research）
    hitl_reselect_of: str  # 审计回带传输键（planner 留痕帧 extra.hitl.reselect_of 源）
    # research/reflect 累积（deepagents 子代理，B4）
    subagent_reports: Annotated[list[dict[str, Any]], add]  # M2 批次 2 reducer 改造：
    #   扇出合流（research 门控/后续 supplement 轮各自增量追加，superstep 末拼接）；
    #   MainState 同名投影保持批次 1 普通类型零改动（两侧形态有意不同——状态契约测试注）
    visited_urls: list[str]
    searched_queries: list[str]
    snapshots: list[dict[str, Any]]  # [{url, object_key, size}]
    collected_sources: list[Candidate]
    reflect_round: int
    gaps: list[dict[str, Any]]  # [{gap, query, origin: "web"|"kb"}]
    # writer/finalize 产出
    report_md: str
    answer_md: str  # TurnRunner 终态落库统一读该键（批次 4 起由 writer 真节点产出）
    # 横切
    usage_total: int  # guards 检查点快照（collector.total()["total_tokens"]——
    #   deep_guards.py 注入面写入；done.usage 仍走 collector（turn_service:1467），
    #   终值回填归批次 4 finalize——ARCH §4.2 finalize 行）
    degraded: bool  # **D2 收敛口径（批次 3 guards 定案）**：deep 节点零写入（骨架
    #   声明保留——ARCH §4.2:503 结构决策不私改）；deep 降级单一事实源=
    #   degraded_reason（guards 产 timeout|budget），degraded=True→source_failure
    #   派生分支（turn_service elif）deep 轮结构性不可达
    degraded_reason: str | None  # "timeout" | "budget" | "source_failure"（api.md §7.2 枚举）
    errors: Annotated[list[dict[str, Any]], add]  # M2 批次 2 reducer 改造：扇出合流
    #   （注解与 MainState 既有横切声明同型——两侧自此一致，R14① 对齐域内）


class TravelState(TypedDict, total=False):
    """travel 模式子图态（travel 批次 2 第一段——仿 DeepState 建模：输入同构 + 产出
    预声明；ADR-012 registry+routing 两步接入第四例，REQ-079/M8/ADR-026）。

    - 输入字段与 FastState/DeepState 同构（mode="travel"；TurnRunner 注入面——
      query_lang 前置判定/memory 注入/safety pre_route 全沿主图壳既有管线零特例）；
    - 产出字段按 api.md §7.4 travel 序列预声明（travel_intake → travel_orchestrate →
      conflict_check → conflict_resolve → travel_writer 逐节点实装时消费；批次 2 桩
      只写 travel_brief/travel_domain_cards/travel_conflicts/travel_fixed/answer_md）；
    - TurnRunner initial_state 逐轮重置全部产出键（跨轮持久面防前轮 travel 产物
      泄漏后轮——MainState 重置面注释同款纪律）；
    - travel 轮零 sources/images 帧（api.md §7.4 :1444 结构性抑制——来源经 TripPlan
      artifacts 通道，批次 4 落地）。
    """

    # 输入（与 FastState/DeepState 同构）
    turn_id: str
    thread_id: str
    user_id: str
    query: str
    mode: Literal["travel"]
    chat_model_key: str
    # ADR-M3：messages/summary 与 MainState 同名投影（R14②）——批次 2 桩零消费，
    # 声明保「输入同构」（checkpointer 跨轮通道对三态一致）
    messages: Annotated[list[AnyMessage], add_messages]
    summary: str
    parent_turn_id: str  # REQ-017 声明保「输入字段同构」（parented 只挂 fast 轮——§2.4）
    parent_sources: list[Candidate]  # REQ-017 声明保「输入字段同构」（travel 零消费）
    parent_block: str  # REQ-017 声明保「输入字段同构」（travel 零消费）
    images: list[str]  # M4 批次 3 同构声明：附图走 vision_note 文字通道，本键恒空
    vision_note: str  # M4 批次 3 同构声明（travel 附图消费面随批次 4 真件另批裁决）
    # M5 批次 2b：与 MainState 同名投影（R14②——travel 轮记忆面零特例，nacos-config
    # §3 v1.77 注；批次 2 桩零消费，真件消费面随批次 4）
    memory_hints: list[str]
    memory_block: str
    memory_inventory_block: str
    memory_inventory_hits: list[dict[str, Any]]
    memory_directive: dict[str, Any] | None
    spec: dict[str, Any]
    query_lang: Literal["zh", "en"]
    # travel 产出（api.md §7.4 travel 序列预声明——批次 2 桩写入面）
    travel_brief: dict[str, Any]  # intake 产出 brief（桩=齐备直通空壳；真件批次 2 后半；
    #                              registry_version 键归批次 5 落库形态——ARCH §4.4
    #                              brief 携带注册表版本，显式登记防遗漏）
    travel_domain_cards: list[dict[str, Any]]  # 四域卡片（transport|hotel|attraction|dining）
    travel_conflicts: list[dict[str, Any]]  # 冲突清单（批次 4 冲突引擎产出）
    travel_fixed: int  # conflict_resolve auto-fix 修复处数（extra.fixed 同源；桩恒 0）
    travel_plan: dict[str, Any]  # TripPlan.model_dump（travel_orchestrate 汇总——批次 4 真件）
    travel_conflict_round: int  # conflict_check 回路计数（批次 4 真件；初始 0）
    travel_artifacts: list[dict[str, Any]]  # trip 登记行（travel_writer 产出→done.artifacts）
    # travel 批次 5 双门（钉定书 §三 A5——图内 state-only，零新落库列；TurnRunner
    # 逐轮重置输出键/复检与恢复路径注入输入键；MainState 同名投影见其批次 5 块）：
    intake_action: str  # intake 门挂起信号：""（常态）|"await"（tier1 缺+执行面在场——
    #                     route_after_intake 挂点臂；关闸/无执行面=批次 2 直通退化 G3）
    intake_requested: dict[str, Any]  # intake_requested SSE 帧载荷（api.md §7.2——
    #                                   fields[]/missing_fields/registry_version/expires_at?）
    intake_resume: dict[str, Any]  # 复检输入（TurnRunner 注入：{brief, registry_fields,
    #                                 timeout_assist?, source?}——regenerate 重规划复检同键）
    intake_wrapup: bool  # 缺目的地收尾信号（timeout_assist+目的地空不可假设——
    #                      route_after_intake END 臂；OQ-14/G2 实施批评审钉字落地面）
    trip_gate_payload: dict[str, Any] | None  # trip_approval 门 gate_payload
    #   （{schema_version:2, kind:"trip_approval", conflicts, budget_overage?,
    #   transport_options}——turn_approvals 复用行载体，R-T6 零 DDL）
    trip_gate_verdict: str  # 门触发源：budget|transport|conflict（verdict 列留痕）
    selection: str  # 阶段 2 输入（TurnRunner 注入）：adjust 选中 transport option_id
    approval_choice: str  # 阶段 2 输入（TurnRunner 注入）：approve|adjust（cancel 不恢复）
    approval_note: str  # 阶段 2 输入（TurnRunner 注入）：裁决补充指令（R35 sanitize 后）
    answer_md: str  # TurnRunner 终态落库统一读该键（travel_writer 产出——行程报告）
    # 横切（与 DeepState 同形——批次 4/5 消费面预声明，桩轮零写入）
    usage_total: int
    degraded: bool
    degraded_reason: str | None
    errors: Annotated[list[dict[str, Any]], add]
