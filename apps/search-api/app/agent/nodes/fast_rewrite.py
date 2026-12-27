"""rewrite 节点（B3 节点 1/5——ARCH §4.1 rewrite 行 / DEV §5.1 五步闭环）。

**职责再分配（v1.33 Decision Model 批次 2，ADR-016 串行先判——拓扑零改动）**：
- `model.mapping.decision` 非空（轮内映射快照）→ 节点内**前置 decision 步骤**
  （`decision_client` 单次 systemone 调用，四题并行：query_type/search_strategy/
  answerable/safety_shadow〔仅观测〕）。判定生效（choice confidence ≥
  `fast.decision.confidence_floor`，逐字段保守回落）时：
  `strategy ∈ {direct, recall}` → **跳过 light 调用**直达 synthesis（省 1.5~6s）；
  `verify/web` → light **瘦身调用**只生成 queries/time_range/memory_directive
  （+safety 初判——判定面本批留 light，契约 v1.33 冻结钉注），decision 回填三分类字段；
- kill switch（decision 空串/缺失，**缺省态**）→ decision 整体跳过，light **全职责
  路径**（分类+判据+queries+safety）= 现状行为，存量轮零行为变化（沿 search_strategy
  v1.20 灰度先例）——done.extra **零 decision_source 键**（api.md v1.26 键可省略口径）；
- decision 失败/超时/解析失败/低置信 → light 全职责路径兜底（**零能力回退**——原
  五件事全量模板 `_load_full_rewrite_template` 逐字节保留，判据面 =
  `common.type_rules` 热更），`decision_source=light_fallback` 留痕，**不置 degraded**；
- shadow（`fast.decision.shadow=true`）→ decision 只观测不生效（light 全职责照常），
  双结果落 done.extra（`decision_shadow` 观测载荷 + light 侧 update）与 Langfuse
  generation metadata。

light 职责面（减面后三件事，v1.33 批次 2 实施指引）：①指代消解 ②queries 产出
（type_query_map 夹取）③safety 初判；query_type/answerable_from_knowledge/
search_strategy 三字段在 decision 生效轮由 decision 承载、在 light 全职责轮仍由
light 判定（原全量模板 + type_rules 判据面逐字节保留——e2e 实证瘦身 schema 串与
全量工具 schema 冲突会致本地 light 校验失败率陡增，prompt schema 串必须与工具
schema 同形）。语言判定已前置纯代码（TurnRunner 注入 `query_lang`，改写不改判
——PRD OQ-2）。

**文件生成意图信号（M7 批次 3，REQ-076——与检索策略正交的输出形态信号）**：
needs_file_gen/file_kind 双路径均由 light 判定（decision 四题不承接该判定面——
kb_route 同款口径）：全职责路径随 RewriteOutput、decision 生效 verify/web 轮随
RewriteSlimOutput 判定并经 `_decision_slim_update`/`_success_update` 归一回填
state；`stage(rewrite,done).extra.file_gen_intent={needs,kind,mode}` 落痕
（api.md §7.4 v1.63/64——评测/审计判读键，前端零渲染义务；needs=false 零键=G3）。
mode 与 `route_after_synthesis` 的 shadow 闸门同谓词（shadow 态=落痕标定期，零
沙箱零 stage(file_gen,*) 帧——「shadow 落痕零沙箱」，路由生效值=state.needs_file_gen
∧ 灰度闸门，本落痕键纯观测）。

**策略灰度安全（v1.20 硬约束，v1.51 沿用）**：字段缺失（旧提示词 v1.18）/ 值非法 / 两兜底
路径一律 `web`——pydantic 缺省 `web` + 修复回喂失败走机制兜底（strategy=web,
answerable=false）。对齐纪律（nacos §1「两字段必须一致」）：`verify → answerable=True`；
`direct`/`recall → answerable=False`；`web → 保留原值`（回滚态 answerable 驱动的
synthesis 变体不变——ARCH §8 B9①）。recall 强制 false 的理由=**历史 ≠ 知识**。
decision 生效轮同纪律（`_aligned_answerable` 复用）。

失败语义（ARCH §4.1/§6.2，不终止两路径）：
- **校验失败**（结构化输出解析/校验不过）→ 修复回喂 1 次（§6.2 P1）→ 仍失败按
  factoid 档 / 3 query 机制兜底（显式常量，**不经 type_query_map 夹取**）；
- **传输失败**（网络/超时类，`default_retry_on` 分类判据）→ 按 spec.retry（轮内快照，
  OQ-11 同源）重试 + 退避 jitter → 耗尽 → 降级原始 query 单发；deadline-aware（§6.2 P0）；
- decision 生效轮的**瘦身调用失败**（校验/传输）→ light 全职责路径接管
  （decision_source=light_fallback——轮判定源以最终产出方为准）。

兜底可见面（2026-11-13 B 裁决）：两兜底路径**不再置 FastState.degraded**——rewrite
兜底不属 api.md §7.2 degraded_reason 枚举（timeout/budget/source_failure）任一语义；
降级观测面收敛在 stage done.extra={fallback} + state.errors[] + AgentLog 埋点。

**Layer 2 输入安全拦截（B13，api.md §7.4 v1.23）**：safety 初判字段
（`none|danger|profanity|privacy|politics`，缺省 `none` 灰度安全）。仅 LLM 成功路径
判读：`spec.safety` enabled 且 mode=hybrid 且初判 ∈ {danger, profanity, privacy,
politics} → 类别化拒答话术 → stage(rewrite, failed, detail="安全拦截") →
ContentRejectedError。**机制兜底/传输兜底路径与 decision direct/recall 轮（零 light
判读面）不判 safety**：Layer 1（主图壳 pre_route 词表硬命中 / grey LLM 复核）已对该
query 前置覆盖；decision 的 safety_shadow 仅观测记录、不参与拦截（契约保守口径）。

**谓词化路由（REQ-080 Phase 1，ADR-027 / nacos-config.md v1.82 / api.md v1.70）**：
LLM 面谓词承载=**单管道枚举字段 `utterance_type`**（`question|request|statement|
statement_claim`，schema 首位、缺省 `question`=让权 LLM→派生 `(True, False)`，旧
教形无字段时行为逐字节现状 G3）；两谓词 `has_request`/`external_claim` 由纯函数
`derive_predicates` 代码派生（`decision_client` 单一事实源，light/decision 两路
共用——请求句 `external_claim` 恒 False）。策略唯一权威出口=纯函数
`resolve_search_strategy`（签名/真值表本批零变更；`fast.predicate_routing_enabled`
门控，**缺省 false = 仲裁旁路**〔谓词与候选照常留痕=shadow 观测载体〕）：
`!has_request ∧ !external_claim → direct`；`!has_request ∧ external_claim →
grounded`（`grounded.enabled=true`，否则 direct+候选留痕）；`has_request → LLM
strategy`（既有判定不动）。`grounded` 仅代码派生（Phase 1 闸恒 false 不可达、映射
direct）——LLM 面 `SearchStrategy` 四值 Literal 不动（state.py 同源）。三出口
（`_success_update` / `_decision_update` / `_decision_slim_update`）统一经
`_apply_search_strategy_arbitration`；留痕=五可省键（`has_request`/`external_claim`
为派生值、仅 LLM 输出含 `utterance_type` 字段时携带、`grounded_candidate`/
`claim_query` 候选轮携带、`llm_strategy` 仅翻键态且仲裁改写策略时携带）；谓词
定义唯一落点=Nacos `common.type_rules`（内置全量模板 `rewrite_full.txt` 内嵌
schema 串改单枚举键首位、零教学）。

纯函数边界：节点无 DB/EventBus；提示词经 AssetCenter 内存快照解析（未启动回落内置
默认）；LLM 工厂（`build_light_model`）与 decision 调用（`run_decision`）可注入可
mock——单测全 mock 零网络。
memory_directive 为 M5 批次 2b 显式记忆通道（memory-api.md §3.1，已启用）：LLM 成功
路径解析后写 state.memory_directive（TurnRunner updates 捕获 → save_explicit，§7
来源白名单：本节点输入只有 query+线程消息）；零指令轮零键（G3）；不入 stage done
.extra（契约未钉键，反馈载体=done.memory_saved §5.1）。`strategy` 恒随
stage(rewrite,done).extra 留痕（api.md §7.4 v1.14 direct 形态钉死
`extra.strategy=direct`；verify/web 轮为观测增量，M4 按策略分桶）；decision 启用轮
`extra.decision_source` 留痕（api.md v1.26：decision | light_fallback | shadow 三值，
键可省略——kill switch 轮与存量轮不携带）；needs_file_gen=true 轮
`extra.file_gen_intent={needs,kind,mode}` 意图留痕（M7 批次 3，REQ-076——api.md
§7.4 v1.63/64，needs=false 零键 G3）。
"""

import asyncio
import json
import random
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from langchain_core.exceptions import OutputParserException
from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, Field, ValidationError, field_validator

from app.agent.decision_client import (
    UtteranceType,
    align_answerable,
    derive_predicates,
    resolve_decision_params,
    run_decision,
)
from app.agent.graphs.signals import emit_stage
from app.agent.nodes.hitl_override import emit_override_trace, override_fallback_errors
from app.agent.nodes.kb_route import ROUTE_FALLBACK, correction_round_of
from app.agent.guards import (
    ContentRejectedError,
    TurnCanceledSignal,
    TurnDeadline,
    default_retry_on,
    ensure_not_canceled,
    llm_timeout_s,
    retry_policy_from_spec,
)
from app.agent.prompts import render_prompt, resolve_prompt
from app.agent.context.time_anchor import render_time_block
from app.agent.safety import generate_rejection_reply, load_safety_config
from app.agent.memory.explicit_directive import DIRECTIVE_OVERFLOW_NOTE, has_directive_overflow
from app.agent.memory.short_memory import (
    format_history_block,
    history_window_from_messages,
    summary_context_block,
    window_turns_from_spec,
)
from app.agent.state import MemoryDirective, coerce_memory_directive
from app.config_center.defaults import MODEL_MAPPING_CONFIG
from app.core.config import litellm_settings
from app.core.logger import AgentLog

__all__ = [
    "MECHANISM_FALLBACK_QUERY_COUNT",
    "MECHANISM_FALLBACK_QUERY_TYPE",
    "FALLBACK_SEARCH_STRATEGY",
    "TRANSPORT_FALLBACK_QUERY_TYPE",
    "ResolvedSearchStrategy",
    "RewriteOutput",
    "RewriteSlimOutput",
    "SafetyFlag",
    "SearchStrategy",
    "UtteranceType",
    "build_light_model",
    "derive_predicates",
    "resolve_search_strategy",
    "rewrite",
]

#: 机制兜底显式常量（ARCH §4.1 v1.4 澄清：类型按 factoid、query 数固定 3，不经夹取）
MECHANISM_FALLBACK_QUERY_TYPE: str = "factoid"
MECHANISM_FALLBACK_QUERY_COUNT: int = 3
#: 传输降级路径的类型标注（未分类诚实标注，评测按 other 分桶；单发原始 query）
TRANSPORT_FALLBACK_QUERY_TYPE: str = "other"
#: 两兜底路径的检索策略（nacos §1 v1.20 回落规则：兜底态 strategy=web、answerable=false）
FALLBACK_SEARCH_STRATEGY: str = "web"

#: 纠错重写反馈块（B19 plan §4.4「带反馈重写」——rewrite prompt 尾部追加；系统注入
#: 声明行防混淆，零用户文本回显。第二趟强制 hybrid=web+kb 并行补查）
_CORRECTION_FEEDBACK = (
    "\n\n【纠错重写提示（系统注入，非用户输入）】上一趟知识库检索供给不足"
    "（KB 零命中或得分过低）。本轮强制 hybrid：请重写 queries 以兼顾网络检索与"
    "知识库检索（queries 将同时发 web 与 kb 两通道），纠正只查知识库导致的覆盖缺口。"
)

QueryType = Literal[
    "factoid",
    "list",
    "comparison",
    "multi_facet",
    "temporal",
    "how_to",
    "navigational",  # v1.51：导航查询（官网/下载/入口/登录页类——结论单一，clamp 1 query）
    "other",
]

#: 检索策略四值（v1.44 B9 三值 / v1.51 +recall——「搜不搜」正交维度）
#: - direct：免检索直答轮（零事实面）；recall：回顾整理轮（历史重新生成，免检索直达）；
#: - verify ≡ answerable=true；web 默认全管道。
SearchStrategy = Literal["direct", "verify", "web", "recall"]

#: 仲裁出口五值（REQ-080 Phase 1，ADR-027 / api.md v1.69——LLM 面四值 / state 面五值
#: 双口径的局部类型）：`grounded` 仅代码在 `!has_request ∧ external_claim ∧ 两闸开`
#: 时派生，LLM 永不可直接输出（`RewriteOutput` / decision choice 选项仍四值 Literal）。
#: Phase 1 grounded 闸恒 false 不可达；state.SearchStrategy 四值本段不动（Phase 2 扩）。
ResolvedSearchStrategy = Literal["direct", "verify", "web", "recall", "grounded"]

#: KB 检索档位三值（B19 plan §4.4 / nacos-config §3 kb.route v1.46——与
#: kb_route.KB_ROUTE_VALUES 同域；hybrid 缺省灰度=存量轮零行为变化）
KbRoute = Literal["kb_only", "kb_first", "hybrid"]

#: 输入安全初判四值（B13：none=正常 / danger=危险意图 / profanity=纯辱骂发泄 /
#: privacy=隐私侵害意图；politics=涉政敏感话题讨论请求（v1.32 +，reject-only）；
#: reject 组合约束同 safety.reply——pii 不在本通道，sanitize 面归 sanitizer）
SafetyFlag = Literal["none", "danger", "profanity", "privacy", "politics"]

#: Layer 2 拦截白名单（safety 初判命中且 enabled+hybrid 才拒；none 一律直通）
_REJECT_CATEGORIES: tuple[str, ...] = (
    "danger", "profanity", "privacy", "politics",
)


class RewriteOutput(BaseModel):
    """rewrite 结构化输出（nacos-config.md §1 fast.rewrite 输出 JSON 契约，S15）。

    `search_strategy` 缺省 `web`（v1.20 灰度安全：旧提示词无本字段即全量 web，
    存量轮零行为变化——字段由提示词热更启用）。
    `safety` 缺省 `none`（B13 灰度安全同款：旧提示词无本字段即全量放行，
    存量轮零行为变化；命中拦截面仅成功路径，见 `_safety_gate`）。
    `kb_route` 缺省 `hybrid`（B19 灰度安全同款：旧提示词无本字段即全量 hybrid，
    存量轮零行为变化；值域 kb_only|kb_first|hybrid——nacos-config §3 kb.route
    v1.46；缺省/非法由 pydantic 枚举拒收进修复回喂，兜底路径落 ROUTE_FALLBACK）。

    v1.33 注：本 schema = **light 全职责路径**（kill switch 关闭态 / decision 失败
    兜底态）的输出契约——三分类字段（query_type/answerable/search_strategy）在
    decision 生效轮由 decision 回填、在本路径仍由 light 判定（判据 = questions_json
    附录，见 `_classification_appendix`）。

    REQ-080 Phase 1（nacos-config §1 v1.82 谓词承载形态修订）：`utterance_type` 为
    意图路由单枚举字段（四值，schema 首位——生成序即判序），缺省 `question`=让权
    LLM（旧教形无字段 → 派生 has_request=True/external_claim=False，行为逐字节现状
    G3）；两谓词由 `derive_predicates` 代码派生。谓词定义唯一落点=Nacos
    `common.type_rules`（内置全量模板零教学）。留痕口径：仅字段在场
    （model_fields_set）才落 stage extra（缺字段=零键，不置 null）。
    """

    utterance_type: UtteranceType = "question"
    queries: list[str] = Field(min_length=1)
    query_type: QueryType
    answerable_from_knowledge: bool
    search_strategy: SearchStrategy = "web"
    kb_route: KbRoute = "hybrid"
    safety: SafetyFlag = "none"
    time_range: Literal["day", "week", "month", "year"] | None = None
    # M5 批次 2b（memory-api.md §3.1 载体形态）：结构化对象 {action,text,category}——
    # 缺省 None=绝大多数轮次零产出；字符串形态（旧提示词）经 coerce 兼容承接。
    # 消费面：节点写 state.memory_directive → TurnRunner 调 save_explicit（毫秒级）。
    memory_directive: MemoryDirective | None = None
    # M7 批次 3（REQ-076，nacos-config §1 v1.71/72）：文件生成意图信号——缺省
    # False/None=旧提示词（无本字段）→ pydantic 兜底，存量轮零行为（G3 灰度安全，
    # needs_code_exec 先例同款）；file_kind 开放字符串提示（**非封闭枚举** OQ-74，
    # 语义=用户请求的目标类型；≤32 小写归一软校验在消费侧归一——真实白名单校验
    # 后置收集层 file_gen_collect）。消费面=state 键（route_after_synthesis 第三
    # 条件）+ stage(rewrite,done).extra.file_gen_intent 落痕（api.md §7.4 v1.63/64）。
    needs_file_gen: bool = False
    file_kind: str | None = None

    @field_validator("memory_directive", mode="before")
    @classmethod
    def _coerce_directive(cls, value: Any) -> Any:
        return coerce_memory_directive(value)


class RewriteSlimOutput(BaseModel):
    """light **瘦身调用**输出 schema（v1.33 决策生效 verify/web 轮——ADR-016②）。

    只生成 decision 输出长度 0 天然不可承接的文本生成面字段：queries /
    time_range / memory_directive / safety（**safety 判定面本批留 light**——契约
    v1.33 冻结钉注，B13 两层防御不动）；query_type/answerable/search_strategy 三
    分类字段由 decision 回填（`_decision_slim_update`）。缺省值口径与 RewriteOutput
    一致（safety=none 灰度安全）。
    `kb_route`（B19，修订注 3 Nacos fast.rewrite 键增量）：KB 检索档位由 light 判定
    （decision 未承接该新增判定面）——schema 串与工具 schema 同形纪律（e2e 教训），
    缺省 hybrid 灰度安全。
    `needs_file_gen`/`file_kind`（M7 批次 3，REQ-076）：文件生成意图信号同 kb_route
    口径——判定留 light 瘦身调用（decision 四题不承接），`_decision_slim_update`
    回填 state；缺省 False/None 灰度安全（G3）。
    """

    queries: list[str] = Field(min_length=1)
    kb_route: KbRoute = "hybrid"
    safety: SafetyFlag = "none"
    time_range: Literal["day", "week", "month", "year"] | None = None
    # M5 批次 2b：与 RewriteOutput.memory_directive 同构（§3.1 载体对象形态）
    memory_directive: MemoryDirective | None = None
    # M7 批次 3（REQ-076）：与 RewriteOutput 同构（开放字符串提示非封闭枚举 OQ-74；
    # 缺省 False/None=旧提示词兜底 G3 零行为）
    needs_file_gen: bool = False
    file_kind: str | None = None

    @field_validator("memory_directive", mode="before")
    @classmethod
    def _coerce_directive(cls, value: Any) -> Any:
        return coerce_memory_directive(value)


class _LightPhaseFailure(Exception):
    """瘦身调用终局失败信号（校验回喂仍败/传输耗尽）——rewrite 捕获后回退 light
    全职责路径（decision_source=light_fallback），不抛穿节点。"""


# ---- 检索策略谓词化仲裁 + 留痕（REQ-080 Phase 1，ADR-027 / PRD §14.2.1）----


def _normalize_llm_strategy(value: Any) -> SearchStrategy:
    """LLM 面 `search_strategy` 归一（nacos-config §1 v1.20 回落规则）：四值内原样，
    非法值/`grounded`（非 LLM 可输出值）一律回落 web——再进仲裁。"""
    if value == "direct":
        return "direct"
    if value == "verify":
        return "verify"
    if value == "recall":
        return "recall"
    return "web"


def resolve_search_strategy(
    has_request: bool,
    external_claim: bool,
    llm_strategy: str,
    *,
    predicate_routing_enabled: bool,
    grounded_enabled: bool,
) -> ResolvedSearchStrategy:
    """策略唯一权威出口（REQ-080 Phase 1，ADR-027；PRD §14.2.1 路由表，表驱动单测逐格）。

    - `predicate_routing_enabled=false`（缺省）→ **仲裁旁路**：策略=LLM 值（谓词与候选
      留痕照常，shadow 观测载体；LLM strategy 重新权威）；
    - `has_request=true` → LLM 值（既有 recall/verify/web/direct 判定不动）；
    - `!has_request ∧ !external_claim` → `direct`（纯社交/共情/建议，只允许稳定知识）；
    - `!has_request ∧ external_claim` → `grounded`（`grounded_enabled=true`）｜`direct`
      （闸关缺省，候选降级）；
    `!has_request` 轮在结构上不可达 web/verify 全量扇出（三亚案级联根治）。
    LLM 输出非法值/`grounded` 一律先按既有回落规则（web）归一；谓词与 LLM 矛盾
    （如 `has_request=false ∧ strategy=web`）以谓词为准。
    """
    normalized = _normalize_llm_strategy(llm_strategy)
    if not predicate_routing_enabled:
        return normalized
    if has_request:
        return normalized
    if not external_claim:
        return "direct"
    return "grounded" if grounded_enabled else "direct"


def _fast_section_of(spec: Any) -> Any:
    """`spec.fast` 节取值（兼容 Mapping 快照与属性载体对象）。"""
    if isinstance(spec, Mapping):
        return spec.get("fast")
    return getattr(spec, "fast", None)


def _predicate_routing_enabled(spec: Any) -> bool:
    """`spec.fast.predicate_routing_enabled` 读取（REQ-080 Phase 1，缺省 false）。

    防御式缺省：spec/fast 节缺失、键缺失、非严格布尔 True 一律 False（缺省 false
    灰度安全 G3 = 仲裁旁路）；兼容 Mapping（生产 spec 快照 dict）与属性载体对象。
    Phase 2 换 FastSpec 强类型后此处为直读接缝（保留 `is True` 严格布尔口径）。
    """
    fast_section = _fast_section_of(spec)
    if isinstance(fast_section, Mapping):
        return fast_section.get("predicate_routing_enabled") is True
    if fast_section is not None:
        return getattr(fast_section, "predicate_routing_enabled", False) is True
    return False


def _grounded_enabled(spec: Any) -> bool:
    """`spec.grounded.enabled` 灰度闸读取——**Phase 1 恒 False**（`spec.grounded` 节
    Phase 2 才存在）。Phase 2 替换点：改读 `spec.grounded.enabled`（节缺失/非严格
    True → False，节缺失=合法回落关闭态）。"""
    return False


def _apply_search_strategy_arbitration(
    *,
    has_request: bool,
    external_claim: bool,
    llm_strategy: str,
    spec: Any,
) -> SearchStrategy:
    """三出口共享接线（`_success_update` / `_decision_update` / `_decision_slim_update`）：
    调 `resolve_search_strategy` 产终态策略；Phase 1 grounded 映射 direct（state 面
    四值 Literal 本段不动）。"""
    resolved = resolve_search_strategy(
        has_request,
        external_claim,
        llm_strategy,
        predicate_routing_enabled=_predicate_routing_enabled(spec),
        grounded_enabled=_grounded_enabled(spec),
    )
    if resolved == "grounded":
        # Phase 2 state Literal +grounded 后移除本映射（本段 grounded 恒不可达——
        # grounded 闸恒 False；留痕候选由 _predicate_trace_extra 承载）。
        return "direct"
    return resolved


def _arbitration_trace_extra(
    update: Mapping[str, Any], *, llm_strategy: str, spec: Any
) -> dict[str, Any]:
    """仲裁修正观测可省键 `llm_strategy`（api.md §7.2 v1.69 同日评审钉正）：
    **仅翻键态（`predicate_routing_enabled=true`）且仲裁改写了策略（LLM 原始 ≠ 最终）
    的轮次携带** LLM 原始 `search_strategy` 值；缺省关态/未改写轮零键（不置 null
    不伪造——G3 存量轮逐字节不变）；A78「仲裁修正率」重建载体。"""
    if not _predicate_routing_enabled(spec):
        return {}
    llm_value = _normalize_llm_strategy(llm_strategy)
    if update.get("search_strategy") == llm_value:
        return {}
    return {"llm_strategy": llm_value}


def _predicate_trace_extra(
    update: Mapping[str, Any],
    *,
    has_request: bool | None,
    external_claim: bool | None,
) -> dict[str, Any]:
    """谓词与 grounded 候选留痕四可省键（api.md §7.2 v1.69 / PRD §14.2.5）。

    - `has_request` / `external_claim`：`None` = LLM 输出缺字段 → **零键**（不置
      null 不伪造——旧教形零键，与 pydantic 缺省值区分）；
    - `grounded_candidate` / `claim_query`：候选轮（`!has_request ∧ external_claim
      ∧ claim_query 非空`；`claim_query = rewritten_queries[0]`）携带；非候选零键；
      仲裁开关与 grounded 闸各两态均判定并留痕（shadow 观测载体）。
    """
    trace: dict[str, Any] = {}
    if has_request is not None:
        trace["has_request"] = has_request
    if external_claim is not None:
        trace["external_claim"] = external_claim
    # 候选判定用生效值（缺字段 = pydantic 缺省：has_request=True / external_claim=False）
    effective_has_request = has_request if has_request is not None else True
    effective_external_claim = (
        external_claim if external_claim is not None else False
    )
    queries = update.get("rewritten_queries")
    claim_query = ""
    if isinstance(queries, (list, tuple)) and queries:
        first = queries[0]
        claim_query = first.strip() if isinstance(first, str) else ""
    if not effective_has_request and effective_external_claim and claim_query:
        trace["grounded_candidate"] = True
        trace["claim_query"] = claim_query
    return trace


def _rewrite_output_predicate_trace(
    parsed: RewriteOutput, update: Mapping[str, Any], spec: Any = None
) -> dict[str, Any]:
    """light 全职责成功路径留痕：`utterance_type` 字段在场（model_fields_set）判定
    ——旧教形零键；在场时落 `derive_predicates` 派生两值；另含仲裁修正观测键
    （仅翻键态且仲裁改写策略时携带）。"""
    fields_set = parsed.model_fields_set
    if "utterance_type" in fields_set:
        has_request, external_claim = derive_predicates(parsed.utterance_type)
    else:
        has_request = external_claim = None
    trace = _predicate_trace_extra(
        update, has_request=has_request, external_claim=external_claim
    )
    trace.update(
        _arbitration_trace_extra(
            update, llm_strategy=parsed.search_strategy, spec=spec
        )
    )
    return trace


def _decision_predicate_trace(
    outcome: Any, update: Mapping[str, Any], spec: Any = None
) -> dict[str, Any]:
    """decision 路径留痕：仅 LLM 实际作答（`utterance_type_source=decision`）的
    谓词进 extra（派生值）——题缺失/低置信→保守缺省不伪造为 LLM 输出（旧教题面
    零键口径）；另含仲裁修正观测键（仅翻键态且仲裁改写策略时携带）。"""
    if getattr(outcome, "utterance_type_source", "conservative") == "decision":
        has_request, external_claim = derive_predicates(
            getattr(outcome, "utterance_type", None)
        )
    else:
        has_request = external_claim = None
    trace = _predicate_trace_extra(
        update, has_request=has_request, external_claim=external_claim
    )
    trace.update(
        _arbitration_trace_extra(
            update, llm_strategy=outcome.search_strategy, spec=spec
        )
    )
    return trace


def build_light_model(mapping: Mapping[str, Any] | None = None) -> Any:
    """light 模型实例：别名 = 轮内模型映射快照 `model.mapping.light`（OQ-11 同源）。

    映射缺省（Studio 直跑/无注入面）回落 config_center 内置默认。import
    reasoning_chat_model 即注册 openai_reasoning provider（R8）——qwen 同形 reasoning
    字段自动并入、普通路径零扰动；采样参数不写死（§6.7：由网关模型配置注入）。

    `stream_usage=True`（M2 批次 1 usage 方案 A，docs/m2-usage-probe-batch0.md §4）：
    显式 base_url 下 langchain-openai 不自动置位（probe §2.2 因果链 2）——本通道现走
    disable_streaming 非流式（usage 由响应体自带，不受此参数影响）；若 light 通道未来
    被流式消费（如批次 2 子代理档位探针），流式调用的 `AIMessageChunk.usage_metadata`
    即有填充源（网关 ollama 通道透传已活体探针实证）。
    """
    import app.utils.reasoning_chat_model  # noqa: F401 —— 注册副作用（幂等）
    from langchain.chat_models import init_chat_model

    if not isinstance(mapping, Mapping):
        mapping = MODEL_MAPPING_CONFIG
    alias = str(mapping.get("light") or MODEL_MAPPING_CONFIG["light"])
    return init_chat_model(
        model=alias,
        model_provider="openai_reasoning",
        base_url=str(litellm_settings.base_url),
        api_key=litellm_settings.api_key.get_secret_value(),
        # R7 验证/部署口径（ARCH §10 R7 行 S0 结论 + reasoning_chat_model docstring 部署注）：
        # ① temperature=0——结构化输出合法率 19/20 于 temperature=0 实证；
        # ② max_tokens ≥8192——思考模型思维链可耗尽全部输出预算（实测 2048 下 3/3 空输出）；
        # ③ think=false（B3 rewrite 实证）——qwen3.5 思考期 60~150s 远超 fast.llm_timeout_s=30
        #    契约值与 P50 ≤30s 预算；light 通道消费面 = S15 结构化输出（无需思维链），关思考后
        #    单调用 ~1.5s 且工具调用稳定。litellm_params 不透传 think（实测），故逐请求 extra_body
        #    注入；num_ctx=8192 在网关 light 条目（deploy/litellm/config.yaml）。
        # ④ disable_streaming=True（2026-11-13 A 裁决根因修复，Langfuse GENERATION 实证）：
        #    langgraph stream_mode=["messages",...] 向图内 runnable 注入 token handler，
        #    langchain 据此强制本调用走流式 → litellm ollama provider 流式路由 /api/generate
        #    （ndjson）→ tools 语义降级 → qwen3.5:4b 把工具调用写成文本 JSON（无 tool_calls）
        #    → parser 返回 None → ValidationError → mechanism 兜底（性能抽样 41/41 全兜底、
        #    +~2.8s/轮双重调用）。light 通道 = S15 结构化输出，零流式消费面；禁流式后注入不再
        #    劫持，请求回落 /api/chat（tools 原生支持）。synthesis 流式走 chat-standard 实例
        #    （resolve_chat_model），不受本参数影响；R14③ 本就只放行 synthesis token 事件。
        temperature=0,
        max_tokens=8192,
        stream_usage=True,  # usage 方案 A（M2 批次 1）：见本函数 docstring——非流式通道不受影响
        extra_body={"think": False},
        disable_streaming=True,
    )


def _format_history(state: Mapping[str, Any]) -> str:
    """短期记忆 → 提示词文本块（ADR-M3 批次 2a：原料=checkpointer messages 沉淀窗口——
    running summary 标签行 + 最近 window_turns 对 Q:/A:（沉淀头 ≤500，重定窗后的新窗；
    旧 SQL 行集 a_head≤200 形态随 history 注入下线废除，Q:/A: 渲染形态不变）。"""
    spec = state.get("spec")
    window = window_turns_from_spec(spec if isinstance(spec, Mapping) else None)
    items = history_window_from_messages(state.get("messages"), window)
    blocks = [
        block
        for block in (
            summary_context_block(state.get("summary")),
            format_history_block(items),
        )
        if block
    ]
    return "\n\n".join(blocks)


def _memory_hints_block(state: Mapping[str, Any]) -> str:
    """`{{memory_hints}}` 渲染值（M5 批次 2b——memory-api.md §2 rewrite 通道成品）。

    state.memory_hints = TurnRunner 图前 pack_injection 产出（source/language/region
    类记忆条目，已过 score_eff 过滤与 token 帽）——逐条一行渲染；空表/缺键渲染空串
    （=启用前现状逐字节，G3）。纯取值拼接：包裹/过滤/裁剪链在 TurnRunner 前置完成。
    """
    hints = state.get("memory_hints")
    if not isinstance(hints, list):
        return ""
    lines = [str(hint).strip() for hint in hints if isinstance(hint, str) and hint.strip()]
    return "\n".join(lines)


def _render_prompt(state: Mapping[str, Any], query_lang: str) -> str:
    """fast.rewrite 模板渲染（v1.33 减面版四占位符——decision 生效 verify/web 轮的
    light 瘦身调用专用）。

    减面后模板零 {{type_rules}} 引用（decision 生效轮判据面 = fast.decision.questions_json
    经 decision_client 装配）；变量映射仍携带 type_rules——Nacos 发布过渡窗的存量旧值
    （v1.32 全量模板）引用它时渲染不炸（render_prompt 只对「缺变量」fail-fast，多变量
    无害），两形态兼容。
    query_lang 由调用方解析后传入（TurnRunner 前置纯代码判定值，改写不改判——PRD
    OQ-2；Layer 2 拒答话术消费同一值，单一来源防漂移）。
    """
    return render_prompt(
        resolve_prompt("fast.rewrite"),
        {
            "type_rules": resolve_prompt("common.type_rules"),
            "query_lang": query_lang,
            # M5 批次 2b：记忆→查询改写通道成品（TurnRunner 图前 pack_injection 注入
            # state.memory_hints；空=渲染空串，现状逐字节 G3）
            "memory_hints": _memory_hints_block(state),
            "history": _format_history(state),
            "query": str(state.get("query") or ""),
            # M4 批次 3（REQ-025）：附图转写成品块——注入链（过滤/转义/包裹）已在
            # TurnRunner 前置步骤完成，state.vision_note 即成品块，此处纯取值拼接
            # （恒传键：code_exec_block「旧模板忽略=G3」先例 deep_writer.py:296-300；
            # 空串零字节=G3 无图轮逐字节）
            "vision_note": state.get("vision_note") or "",
            # REQ-078 L1：实时时间锚成品块——恒传键纯拼接（旧 Nacos 模板无占位符
            # 时被渲染器忽略=G3 零行为；单一事实源 app/agent/context/time_anchor.py）
            "time_block": render_time_block(),
        },
    )


@lru_cache(maxsize=1)
def _load_full_rewrite_template() -> str:
    """light 全职责路径模板（v1.33——原五件事全量模板逐字节保留）。

    减面后 `fast.rewrite`（Nacos 键）承载瘦身版（decision 生效 verify/web 轮专用）；
    kill switch 关闭态 / decision 失败兜底态的 light 全职责路径**不消费该键**，改用
    本内置全量模板（原模板逐字节保留——含 {{type_rules}} 引用，判据面 =
    `common.type_rules`（Nacos 热更，与 questions_json 双侧同步纪律不变））。保留
    理由（e2e 实证，test_fast_round_contract direct 判例）：瘦身 schema 串 + 分类附录
    与全量 RewriteOutput 工具 schema 冲突，本地 light 模型（qwen3.5:4b）校验失败率
    陡增直入机制兜底——**prompt schema 串与工具 schema 必须同形**。本文件为无键
    内置资产（不注册 BUILTIN_PROMPT_FILES、不经 Nacos——兜底路径的模板面静态，
    判据面仍经 {{type_rules}} 热更；变更随代码发布）。
    """
    return (
        Path(__file__).resolve().parent.parent / "prompts" / "fast" / "rewrite_full.txt"
    ).read_text(encoding="utf-8")


def _render_full_prompt(state: Mapping[str, Any], query_lang: str) -> str:
    """light 全职责路径 prompt：原五件事全量模板渲染（= v1.33 前现状逐字节）。

    变量集五件套（type_rules/query_lang/memory_hints/history/query）与减面前
    `_render_prompt` 完全一致——kill switch 关闭态 = 现状行为回归锁（e2e
    test_fast_round_contract 三判例 + unit kill switch 回归锁同证）。
    """
    return render_prompt(
        _load_full_rewrite_template(),
        {
            "type_rules": resolve_prompt("common.type_rules"),
            "query_lang": query_lang,
            # M5 批次 2b：同 _render_prompt——记忆→查询改写通道成品纯取值拼接
            "memory_hints": _memory_hints_block(state),
            "history": _format_history(state),
            "query": str(state.get("query") or ""),
            # M4 批次 3（REQ-025）：同 _render_prompt——成品块恒传键纯拼接
            "vision_note": state.get("vision_note") or "",
            # REQ-078 L1：同 _render_prompt——实时时间锚恒传键纯拼接
            "time_block": render_time_block(),
        },
    )


def _content_text(message: Any) -> str:
    """模型消息 content → 文本（str 直取；list-of-blocks 拼文本块；其余空串）。"""
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(block.get("text") or "")
            for block in content
            if isinstance(block, Mapping)
        )
    return ""


def _recover_text_json(message: Any) -> dict[str, Any] | None:
    """「模型未调用工具、把结构化结果当文本 JSON 写出」形态的原文提取（fast-P50 基线
    回归修复，2026-12-06——实证见 test_fast_rewrite「文本 JSON 形态承接」段注）。

    只做**提取**不做校验：取首个 `{` 到末个 `}` 的切片 `json.loads`，顶层是对象才返回
    dict；散文/坏 JSON/顶层非对象（数组、标量）/空串一律返回 None。返回值交调用方的
    同一 pydantic schema 严格校验——校验口径零放宽（枚举外值、缺字段照旧进修复回喂）。
    代码围栏（```json … ```）是包裹不是语义——切片天然剥除。
    """
    text = _content_text(message)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(text[start : end + 1])
    except (TypeError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


def _unwrap_structured(raw: Any) -> Any:
    """`with_structured_output(..., include_raw=True)` 返回 → 有效解析值。

    - 工具调用解析成功（`parsed` 非空）→ 原样返回（raw 文本不参与——现状零变化）；
    - `parsed` 为空且 raw 消息文本是 JSON 对象 → 返回该 dict（交同一 schema 严格校验）；
    - 其余 → 原样返回（None → 既有校验失败 → 修复回喂 → 机制兜底，路径逐字节现状）。

    信封判据=`raw`+`parsed` 双键在场（include_raw 固定形态）；非信封（pydantic 实例、
    裸 args dict、None）原样透传。
    """
    if isinstance(raw, Mapping) and "raw" in raw and "parsed" in raw:
        if raw["parsed"] is not None:
            return raw["parsed"]
        recovered = _recover_text_json(raw["raw"])
        if recovered is not None:
            AgentLog(
                message="rewrite 结构化输出以文本 JSON 形态返回（零工具调用）——同 schema 校验承接，零修复回喂",
                graph="fast",
                node="rewrite",
            ).info()
        return recovered
    return raw


def _with_directive_note(state: Mapping[str, Any], prompt: str) -> str:
    """超长显式记忆指令轮：提示词尾部追加固定系统注（A15③——告知模型指令已作废、
    memory_directive 填 null，消除整段照录的输出 token 膨胀；模型不遵从也无碍，
    节点出口另有丢弃兜底，见 `agent.memory.explicit_directive`）。非超长轮零追加=
    现状逐字节（G3）；query 原文逐字节不动。修复回喂提示词由本返回值派生，天然带注。"""
    if not has_directive_overflow(str(state.get("query") or "")):
        return prompt
    return prompt + DIRECTIVE_OVERFLOW_NOTE


def _backfill_empty_queries(raw: Any, query: str) -> Any:
    """旧教形兼容垫片（REQ-080 pivot 修复轮）：`queries` 键缺失或为空列表时补
    `[原始用户 query]`。

    根因：`queries min_length=1` 约束 HEAD 两 schema 皆已有（非新 schema 新增）；
    准确根因=旧教形（新 schema 发布前的 type_rules）缺乏 queries 填充教学，在新
    schema 对照（R4 部署安全探针）中显形——零事实面直答轮（如「谢谢你，帮了大忙！」）
    输出 `queries=[]` → 校验拒收 → 修复回喂失败 → 机制兜底 `search_strategy=web`
    （白搜）。垫片修的是整个类。垫片只做「校验前置最小补全」：不改 pydantic 模型
    字段/约束、不碰 strategy/utterance_type 等其余字段，其余校验违例（枚举外值、
    缺必填字段等）照旧进修复回喂→机制兜底。
    与新教形教学一致（statement 时 queries 填原句 1 条），新教形正常非空输出下
    no-op（G3 零影响）。原句取 state.query（必填 kwarg——缺省静默关闭垫片无信号；
    指代消解前原文即可——direct 轮不消费 queries 路由；web/verify 轮模型本就会填）。
    覆盖形态：垫片仅覆盖文本 JSON 形态（结构化输出 disable_streaming 后的钉死形态，
    R4 实证 44/44）；原生工具调用信封形态不可达（parsed 非空直通），已登记为后续
    观察项。
    留痕只落 AgentLog INFO（`queries_backfilled=true`，不进 SSE `stage(rewrite,done)
    .extra` 契约键集——零契约面新增）。
    """
    if not isinstance(raw, Mapping):
        return raw
    if not isinstance(query, str) or not query.strip():
        return raw
    source: str | None = None
    if "queries" not in raw:
        source = "missing"
    elif raw.get("queries") == []:
        source = "empty"
    if source is None:
        return raw
    AgentLog(
        message=(
            "rewrite 旧教形输出 queries 空缺——兼容垫片补原句 1 条"
            f"（queries_backfilled=true, source={source}）"
        ),
        graph="fast",
        node="rewrite",
    ).info()
    return {**raw, "queries": [query]}


def _extract_slim(raw: Any, *, query: str) -> RewriteSlimOutput:
    """瘦身输出归一校验：结构化输出（pydantic 实例）或裸 dict → RewriteSlimOutput；
    全空白 queries 视为解析失败（与 RewriteOutput 同判）。校验前置经
    `_backfill_empty_queries`（旧教形兼容垫片——queries 缺失/空列表补原句）。"""
    raw = _unwrap_structured(raw)
    raw = _backfill_empty_queries(raw, query)
    parsed = raw if isinstance(raw, RewriteSlimOutput) else RewriteSlimOutput.model_validate(raw)
    if not _dedupe_queries(parsed.queries):
        raise OutputParserException("queries 全为空白——视同结构化输出校验失败")
    return parsed


def _decision_update(
    outcome: Any, spec: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """decision 生效 direct/recall 轮的 state 增量（跳过 light——ADR-016②）。

    rewritten_queries 固定空表：零检索轮 queries 不参与路由（search_fanout 判定
    先于空 queries）；answerable 经 `_aligned_answerable` 对齐（direct/recall →
    False——历史 ≠ 知识纪律，decision 误判 true 亦被修正）；safety 不写 state
    （decision 的 safety_shadow 仅观测不参与拦截，Layer 1 已前置覆盖）。
    REQ-080 Phase 1：策略经 `_apply_search_strategy_arbitration`（decision 谓词喂进
    同一仲裁函数；题缺失保守缺省 true/false；`decision_source` 留痕口径不变）。
    """
    strategy = _apply_search_strategy_arbitration(
        has_request=bool(getattr(outcome, "has_request", True)),
        external_claim=bool(getattr(outcome, "external_claim", False)),
        llm_strategy=outcome.search_strategy,
        spec=spec,
    )
    return {
        "rewritten_queries": [],
        "query_type": outcome.query_type,
        "answerable_from_knowledge": _aligned_answerable(strategy, outcome.answerable),
        "search_strategy": strategy,
        "kb_route": ROUTE_FALLBACK,  # B19：decision 未承接 kb_route 判定面——兜底 hybrid
        "time_range": None,
        "degraded": False,
    }


def _decision_slim_update(outcome: Any, slim: RewriteSlimOutput, spec: Mapping[str, Any]) -> dict[str, Any]:
    """decision 生效 verify/web 轮的 state 增量：decision 回填三分类字段 + light
    瘦身字段合并；queries 经 type_query_map 夹取（夹取键 = decision 的 query_type，
    下游读取点零变化）。REQ-080 Phase 1：策略经 `_apply_search_strategy_arbitration`
    （decision 谓词喂进同一仲裁函数；grounded 闸关→候选降级 direct）。"""
    strategy = _apply_search_strategy_arbitration(
        has_request=bool(getattr(outcome, "has_request", True)),
        external_claim=bool(getattr(outcome, "external_claim", False)),
        llm_strategy=outcome.search_strategy,
        spec=spec,
    )
    update: dict[str, Any] = {
        "query_type": outcome.query_type,
        "answerable_from_knowledge": _aligned_answerable(strategy, outcome.answerable),
        "search_strategy": strategy,
        "kb_route": slim.kb_route,  # B19：kb_route 判定留 light（slim schema 增量同形）
        "time_range": slim.time_range,
        "rewritten_queries": _clamp_queries(slim.queries, spec, outcome.query_type),
        "degraded": False,
    }
    if slim.memory_directive is not None:
        # M5 批次 2b（memory-api.md §3.1）：显式指令进 state——TurnRunner updates
        # 帧捕获后调 save_explicit（§7 来源白名单：本节点输入只有 query+线程消息）；
        # 键仅在指令在场时写入（None 轮 updates 面零键=现状逐字节 G3）。
        update["memory_directive"] = slim.memory_directive.model_dump()
    _apply_file_gen_signal(update, slim.needs_file_gen, slim.file_kind)
    return update


def _apply_file_gen_signal(update: dict[str, Any], needs: Any, kind: Any) -> None:
    """文件生成信号回填（M7 批次 3，REQ-076——`_decision_slim_update` 与
    `_success_update` 共用归一口）：needs=false 一律零键（G3 逐字节，deep_planner
    :294 同款惯例）；needs=true 时 file_kind 归一 strip→lower→≤32 截断（开放字符串
    提示非封闭枚举 OQ-74——形状规整而已，真实白名单校验后置收集层
    file_gen_collect），归一后空串（模型未给类型）零键，落痕面 kind=None
    （api.md §2.5「可为 null〔needs=true 但模型未给出类型〕」）。"""
    if needs is not True:
        return
    update["needs_file_gen"] = True
    normalized = str(kind or "").strip().lower()[:32]
    if normalized:
        update["file_kind"] = normalized


def _file_gen_intent_mode(spec: Mapping[str, Any]) -> str | None:
    """意图落痕 mode 值（api.md §2.5 file_gen_intent.mode——shadow|enforce 且**键
    可省**；终审 #12 落痕保真三形态）。

    与 `graphs/fast.py route_after_synthesis` 的 spec 灰度闸门**同源谓词**：
    fast_enabled 非 true（含节缺失/键缺失/非布尔）→ ``None``（路由不可达=功能关闭
    面，调用方省 mode 键——修前误报 "enforce" 会让评测/审计误计「可执行沙箱轮」；
    落痕对象本体保留，needs/kind 判定数据仍供 A62 对照集消费）｜
    shadow is True → ``"shadow"``（落痕标定期——OQ-66 灰度次序闸门：路由闸门关闭
    零 stage(file_gen,*) 帧零沙箱零 LLM）｜其余 → ``"enforce"``（路由实际可达）。

    判定序=路由同序（先 fast_enabled 后 shadow）；.env SANDBOX_ENABLED 总闸面
    **不进本镜像**（取舍：mode 只镜像 spec 灰度键——spec 快照随轮持久化可审计、
    谓词确定性；总闸为部署态非轮级快照面，残留误差如实挂终审 #12 处置线）。
    """
    section = spec.get("file_gen") if isinstance(spec, Mapping) else None
    if not isinstance(section, Mapping) or section.get("fast_enabled") is not True:
        return None
    if section.get("shadow") is True:
        return "shadow"
    return "enforce"


def _dedupe_queries(queries: list[str]) -> list[str]:
    """strip + 丢弃空白项 + 保序去重（「禁止同义重复凑数」）。"""
    seen: set[str] = set()
    out: list[str] = []
    for query in queries:
        text = query.strip() if isinstance(query, str) else ""
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _clamp_queries(queries: list[str], spec: Mapping[str, Any], query_type: str) -> list[str]:
    """type_query_map 夹取（仅 LLM 合法输出路径）：去重保序 + 上限截断。

    下限不足不伪造（query 内容权威在 LLM）；未命中类型回落 other 档（§3 v1.3）；
    表缺失/结构非法回落 other 档 [2,3]（validator 拒收之外的路由面防线）。
    """
    deduped = _dedupe_queries(queries)
    fast_section = spec.get("fast") if isinstance(spec, Mapping) else None
    type_query_map = (
        fast_section.get("type_query_map")
        if isinstance(fast_section, Mapping)
        else None
    )
    bounds: Any = None
    if isinstance(type_query_map, Mapping):
        bounds = type_query_map.get(query_type) or type_query_map.get("other")
    cap = 3  # other 档上限兜底
    if isinstance(bounds, (list, tuple)) and len(bounds) == 2:
        try:
            cap = max(1, int(bounds[1]))
        except (TypeError, ValueError):
            cap = 3
    return deduped[:cap]


def _backoff_delay(policy: Any, attempt_index: int) -> float:
    """退避 = initial_interval_s × backoff_factor^attempt；jitter 默认开（§6.2 v1.3）。"""
    base = policy.initial_interval_s * (policy.backoff_factor**attempt_index)
    return random.uniform(0, base) if policy.jitter else base


def _extract(raw: Any, *, query: str) -> RewriteOutput:
    """归一校验：结构化输出（pydantic 实例）或裸 dict → RewriteOutput；全空白 queries 视为解析失败。

    输入可为 include_raw 信封（`_unwrap_structured` 解包——文本 JSON 形态同 schema 承接）。
    校验前置经 `_backfill_empty_queries`（旧教形兼容垫片——queries 缺失/空列表补原句）。"""
    raw = _unwrap_structured(raw)
    raw = _backfill_empty_queries(raw, query)
    parsed = raw if isinstance(raw, RewriteOutput) else RewriteOutput.model_validate(raw)
    if not _dedupe_queries(parsed.queries):
        raise OutputParserException("queries 全为空白——视同结构化输出校验失败")
    return parsed


async def _invoke(
    chain: Any, prompt: str, *, timeout_s: float, config: Any = None
) -> Any:
    """单次结构化调用（LLM 单调用分级超时包络，§6.2）。

    config 显式透传（langgraph 注入的 RunnableConfig：callbacks/metadata/langfuse_*
    契约键随 LLM run 到 Langfuse——trace root 层级与 session=thread_id 依赖此传递）。
    """
    async with asyncio.timeout(timeout_s):
        return await chain.ainvoke(prompt, config=config)


async def _invoke_with_retry(
    chain: Any,
    prompt: str,
    *,
    policy: Any,
    llm_timeout: float,
    budget: TurnDeadline,
    config: Any = None,
) -> Any:
    """带 spec RetryPolicy 的调用：传输类可重试（退避+jitter），校验类即时上抛。

    deadline-aware（§6.2 P0）：重试尝试前查轮级剩余预算——剩余 < 预计单调用成本
    即放弃重试（首试不受预算门控，保证至少一次尝试）。
    """
    last: Exception | None = None
    for attempt in range(policy.max_attempts):
        if attempt:
            if not budget.can_attempt(llm_timeout):
                break
            await asyncio.sleep(_backoff_delay(policy, attempt - 1))
        try:
            return await _invoke(chain, prompt, timeout_s=llm_timeout, config=config)
        except (OutputParserException, ValidationError):
            raise  # 确定性失败——重试同样失败（default_retry_on 同判据），直入修复回喂
        except Exception as exc:
            if not default_retry_on(exc):
                raise
            last = exc
    raise last if last is not None else RuntimeError("重试循环异常退出")


def _fallback_update(
    query: str, *, query_type: str, count: int, reason: str
) -> dict[str, Any]:
    """两路径共同形态：不终止、strategy=web、answerable 保守 false、errors 留痕（§4.1 横切字段）。

    **不置 FastState.degraded**（2026-11-13 B 裁决）：rewrite 兜底不属 api.md §7.2
    degraded_reason 枚举（timeout/budget/source_failure）任一语义——置位会被
    TurnRunner._finish_completed 一律派生为 source_failure（turn_service.py:856），
    把答案完整的正常轮误标「研究未完成/源失败」；轮内降级可见面 = stage
    done.extra={fallback} + errors[]（§6.2 stage detail 半句合规）。

    **search_strategy 回落 web**（nacos §1 v1.20 灰度安全硬约束）：两兜底路径与
    缺省/非法值同口径——旧提示词 + 新代码全量轮零行为变化。
    """
    return {
        "rewritten_queries": [query] * count if query else [],
        "query_type": query_type,
        "answerable_from_knowledge": False,
        "search_strategy": FALLBACK_SEARCH_STRATEGY,
        "kb_route": ROUTE_FALLBACK,  # B19：两兜底路径一律 hybrid（plan §4.4 灰度硬约束）
        "time_range": None,
        "errors": [{"stage": "rewrite", "reason": reason}],
    }


def _aligned_answerable(strategy: str, answerable: bool) -> bool:
    """策略↔answerable 对齐（nacos-config.md §1 v1.20 纪律：两字段必须一致）——
    v1.62 混合规则护栏：委托 `decision_client.align_answerable` 单一事实源
    （解析侧回填已对齐 + 本消费侧复判的幂等双防线；护栏介入由 outcome 的
    `answerable_source=guard` 标注）。

    - `verify`：强制 True（模型判 verify 但答 false 时以 strategy 为准修正）；
    - `direct`：强制 False（零事实面轮；synthesis 变体消费 strategy，不读该位）；
    - `recall`：强制 False（v1.51——**历史 ≠ 知识**：线程私有内容不属模型通用稳定知识，
      不宣称「参数可答」；即使模型误置 true 亦对齐到 false）；
    - `web`：**保留原值**——回滚态（web + answerable=true）仍切「先知识后取证」段，
      旧提示词 + 新代码的合成行为零变化（ARCH §8 B9① 明文）。
    """
    return align_answerable(strategy, answerable)


def _success_update(parsed: RewriteOutput, spec: Mapping[str, Any]) -> dict[str, Any]:
    """合法输出 → state 增量（策略仲裁 + answerable 对齐 + query 夹取）。

    REQ-080 Phase 1：策略唯一权威出口=`_apply_search_strategy_arbitration`（谓词仲裁；
    仲裁开关缺省关=LLM 策略权威，G3 零行为）——answerable 按**最终策略**对齐。
    谓词由 `derive_predicates(utterance_type)` 派生（v1.82 单枚举承载）。
    """
    has_request, external_claim = derive_predicates(parsed.utterance_type)
    strategy = _apply_search_strategy_arbitration(
        has_request=has_request,
        external_claim=external_claim,
        llm_strategy=parsed.search_strategy,
        spec=spec,
    )
    update: dict[str, Any] = {
        "query_type": parsed.query_type,
        "answerable_from_knowledge": _aligned_answerable(
            strategy, parsed.answerable_from_knowledge
        ),
        "search_strategy": strategy,
        "kb_route": parsed.kb_route,  # B19：合法输出路径透传（缺省 hybrid）
        "time_range": parsed.time_range,
        "rewritten_queries": _clamp_queries(parsed.queries, spec, parsed.query_type),
        "degraded": False,
    }
    if parsed.memory_directive is not None:
        # M5 批次 2b（§3.1）：显式指令进 state（save_explicit 消费面——同
        # _decision_slim_update 注；零指令轮零键=G3）
        update["memory_directive"] = parsed.memory_directive.model_dump()
    _apply_file_gen_signal(update, parsed.needs_file_gen, parsed.file_kind)
    return update


async def _safety_gate(
    parsed: RewriteOutput,
    spec: Mapping[str, Any],
    query_lang: str,
    config: RunnableConfig | None,
) -> None:
    """Layer 2 输入安全拦截（B13，api.md §7.4 v1.23 错误码 403002 拒绝轮）。

    调用时机 = LLM 成功路径拿到 parsed 后（主调用与修复回喂共用）；**机制兜底/
    传输兜底路径不进本函数**——Layer 1（主图壳 pre_route 词表硬命中 / grey LLM
    复核 reject）已对该 query 前置覆盖，兜底路径本就无可靠 safety 判读面（LLM
    输出未成形），不重复拦截。

    直通三条件（任一命中即放行，判定按灰度安全顺序排布）：初判 ∉ {danger,
    profanity, privacy, politics}（**先行短路**——none 直通 + reject 组合约束同
    safety.reply，pii
    不走本通道；旧提示词全量 none → 零配置判读、零告警面，存量轮日志面亦零
    变化）；`load_safety_config` 返回 None（fail-open：spec 缺 safety 节 /
    enabled=false / mode 非法——本分支仅在模型真打出 flag 时可达，缺节告警
    不刷正常轮）；mode=lexicon（词表模式不消费模型初判，Layer 1 词表为准）。

    命中顺序：类别化拒答话术（SafetyConfig 透传保观测 + RunnableConfig 透传挂
    Langfuse 轮次 trace）→ stage(rewrite, failed, detail="安全拦截",
    extra={safety, layer}) → ContentRejectedError。**raise 点在 rewrite 的
    try/except 兜底族之外**——ContentRejectedError 属 Exception 族，若在兜底
    try 内上抛会被传输兜底 except 吞掉降级，拦截语义即失效；直达 TurnRunner
    走安全拒绝轮收束（error 403002，reply 作为 error.message）。
    """
    if parsed.safety not in _REJECT_CATEGORIES:
        return
    safety_config = load_safety_config(spec)
    if safety_config is None or safety_config.mode != "hybrid":
        return
    reply = await generate_rejection_reply(
        parsed.safety, query_lang, safety_config, config
    )
    emit_stage(
        "rewrite",
        "failed",
        detail="安全拦截",
        extra={"safety": parsed.safety, "layer": "rewrite"},
    )
    raise ContentRejectedError(parsed.safety, reply, layer="rewrite")


async def rewrite(state: Any, config: RunnableConfig | None = None) -> dict[str, Any]:
    """rewrite 节点（fast 子图）：stage(rewrite, done) 收口（running 由 TurnRunner
    图前同步发布——ARCH §4.3 首 stage ≤1s 且无重复 seq）。

    三阶段（v1.33 ADR-016 串行先判，拓扑零改动）：
    ① decision 前置步骤（kill switch 缺省跳过）——direct/recall 生效轮跳过 light
      直接收口；② verify/web 生效轮 light 瘦身调用；③ light 全职责路径（kill
      switch / decision 失败 / shadow / 瘦身失败兜底——现状代码路径逐字保留）。
    """
    ensure_not_canceled(config)  # 节点边界感知协作式取消（R14②：跨子图注入面）

    # B19 纠错第二趟（plan §4.4）：fuse_rerank 后确定性 gate 判不足 → 条件边 Send 回边
    # （payload 携带 correction_round=1）——本趟入口补发 running 帧（首趟 running 由
    # TurnRunner 图前发布；纠错趟自发布保持 running/done 配对——api.md §7.2「同 key
    # 多次出现合法」），第二趟强制 hybrid（update 钉 ROUTE_FALLBACK + 持久化轮帽）。
    correction_pass = correction_round_of(state) >= 1
    if correction_pass:
        emit_stage("rewrite", "running", detail="KB 供给不足——纠错重写（强制 hybrid 补查 web）")

    query = str(state.get("query") or "")
    query_lang = str(state.get("query_lang") or "en")
    spec = state.get("spec")
    spec = spec if isinstance(spec, Mapping) else {}
    fast_section = spec.get("fast") if isinstance(spec, Mapping) else None
    turn_timeout = (
        float(fast_section.get("turn_timeout_s", 120.0))
        if isinstance(fast_section, Mapping)
        else 120.0
    )
    policy = retry_policy_from_spec(spec, "fast")
    llm_timeout = llm_timeout_s(spec, "fast")
    budget = TurnDeadline(turn_timeout)

    configurable = (config or {}).get("configurable") or {}
    mapping = configurable.get("model_mapping")

    # ---- 阶段① decision 前置步骤（ADR-016；kill switch 缺省关闭——params None 直通）----
    params = resolve_decision_params(mapping)
    decision_source: str | None = None
    extra_parts: dict[str, Any] = {}
    update: dict[str, Any] | None = None
    # v1.46 HITL 手动重选：kb_only ∧ KB 不可用 → errors[] 诊断条（非降级）——
    # router（search_fanout）已按回落 web 直跑，本节点只补诊断留痕（router 无 state
    # 写面）；override 缺席恒空表（G3 零键零成本）。
    override_errors = override_fallback_errors(state)
    #: Layer 2 判读对象（B13）——仅成功路径非 None；兜底路径置 None 即不判 safety
    accepted: Any | None = None
    outcome = None
    if params is not None:
        # decision 判定语境（ADR-M3）：历史摘编与 {{history}} 同源——messages 沉淀
        # 窗口条目（{q, a_head≤500}，build_state_text 渲染形态零变化）
        _spec = spec if isinstance(spec, Mapping) else None
        decision_history = history_window_from_messages(
            state.get("messages"), window_turns_from_spec(_spec)
        )
        outcome = await run_decision(
            query=query,
            history=decision_history,
            params=params,
            budget=budget,
            config=config,
        )
        if outcome is None:
            decision_source = "light_fallback"  # 失败/超时/解析失败 → light 全职责兜底
        elif params.shadow:
            # shadow 双跑：decision 只观测不生效（light 全职责照常），双结果落
            # stage extra（decision 侧观测载荷）与 Langfuse generation metadata
            decision_source = "shadow"
            extra_parts["decision_shadow"] = outcome.extra_observation
            outcome = None
        # 已知偏差（code-reviewer P2-1 挂账，Phase 1 不改行为）：decision 分派仍用原始
        # `outcome.search_strategy` 先于仲裁——decision=web 但谓词判 direct 时多一次
        # 无用 light 调用；decision=direct 且闸关候选时无 claim_query 留痕。挂账
        # decision 转正前清偿（含 ARCH §4.1⑤「仲裁后 direct 免 light」与候选需瘦身
        # 调用产出 claim_query 的张力裁决）；Phase 2 分支重排一并处理。
        elif outcome.search_strategy in ("direct", "recall"):
            # decision 判免检索轮 → 跳过 light 调用直达 synthesis（省 1.5~6s）；
            # safety 不判读（零 light 判读面——Layer 1 已前置覆盖，safety_shadow 仅观测）
            # 注：override 轮本分支可达时（decision 启用）扇出仍按 override 直跑
            # （search_fanout 在 recall 判定之前分流）——留痕帧照发不漏。
            update = _decision_update(outcome, spec)
            if override_errors:
                update["errors"] = [*(update.get("errors") or []), *override_errors]
            emit_stage(
                "rewrite",
                "done",
                extra={
                    "strategy": update["search_strategy"],
                    "decision_source": "decision",
                    **_decision_predicate_trace(outcome, update, spec),
                },
            )
            emit_override_trace(state, "rewrite")
            return update
        else:
            decision_source = "decision"  # verify/web 生效轮 → 瘦身调用

    # ---- 阶段② decision 生效 verify/web 轮：light 瘦身调用（queries/time_range/ ----
    # ---- memory_directive/safety——三分类字段由 decision 回填）                  ----
    if decision_source == "decision" and outcome is not None:
        try:
            update, accepted, slim_parts = await _light_slim_phase(
                state,
                query,
                query_lang,
                spec,
                mapping,
                policy=policy,
                llm_timeout=llm_timeout,
                budget=budget,
                config=config,
                outcome=outcome,
            )
            extra_parts.update(slim_parts)
        except (TurnCanceledSignal, ContentRejectedError):
            raise  # 取消非故障 / 安全拒绝直达 TurnRunner（不在兜底族内吞掉）
        except Exception:
            # 瘦身调用终局失败 → light 全职责路径接管（零能力回退；轮判定源以最终
            # 产出方为准）
            decision_source = "light_fallback"
            update = None
            accepted = None

    # ---- 阶段③ light 全职责路径（kill switch / decision 失败 / shadow / 瘦身失败）----
    if update is None:
        update, accepted, extra_parts = await _light_full_phase(
            state,
            query,
            query_lang,
            spec,
            mapping,
            policy=policy,
            llm_timeout=llm_timeout,
            budget=budget,
            config=config,
            extra_parts=extra_parts if decision_source == "shadow" else {},
        )

    # Layer 2 安全拦截门（B13）：仅 LLM 成功路径判 safety；命中即 emit failed +
    # raise ContentRejectedError——raise 点在兜底 except 族之外（该异常属
    # Exception 族，兜底 try 内上抛会被传输兜底吞掉），直达 TurnRunner 拒绝轮；
    # 兜底路径与 decision direct/recall 轮 accepted=None 自然跳过（Layer 1 已前置
    # 覆盖，见 _safety_gate）
    # A15③ 超长显式记忆指令的确定性作废（agent.memory.explicit_directive）：query 侧
    # 已判定超长 → 模型仍产出的 memory_directive（照录/截短/概括任一形态）一律不写
    # state，TurnRunner 零 save_explicit 调用（列表无新增、无反馈）。成功路径单收口点
    # （全职责/瘦身/修复回喂三路径汇于此）；decision direct/recall 轮零指令键不经此。
    if update.get("memory_directive") is not None and has_directive_overflow(query):
        del update["memory_directive"]
        AgentLog(
            message=(
                "显式记忆指令超长作废（query 侧确定性判定，丢弃模型产出的 "
                f"memory_directive）：query_len={len(query)}"
            ),
            graph="fast",
            node="rewrite",
        ).info()

    if accepted is not None:
        await _safety_gate(accepted, spec, query_lang, config)

    # B19 纠错第二趟收口：强制 hybrid（与 kb_route.resolve 第二趟判定同谓词双防线）
    # + 轮帽持久化（correction_round ≥1 → 后续 fuse_rerank 条件边不再回边）。
    if correction_pass:
        update["kb_route"] = ROUTE_FALLBACK
        update["correction_round"] = correction_round_of(state) + 1

    # strategy 恒随 done.extra 留痕（direct 形态为 api.md §7.4 钉死形态；verify/web
    # 轮为观测增量）+ 分支标注（fallback / memory_directive / decision_source /
    # decision_shadow）合并——decision_source 仅 decision 启用轮携带（api.md v1.26
    # 键可省略口径：kill switch 轮与存量轮零携带）。
    # B19：kb_route 仅非缺省值携带（api.md v1.33 判定行「键可省」——hybrid 存量轮
    # 零键）；纠错趟 extra.correction=true 留痕（键可省同口径）。
    extra = {"strategy": update["search_strategy"], **extra_parts}
    if update.get("needs_file_gen") is True:
        # M7 批次 3（REQ-076 意图落痕，api.md §7.4 v1.63/64 / §2.5）：意图留痕键
        # （评测/审计判读键，前端零渲染义务）——needs=false 零键=G3 逐字节存量轮
        # turn_events 不变（deep_planner 同款惯例）。
        # ★语义钉注（shadow 落痕零沙箱）：本键为**纯观测留痕**，路由不读本键——
        # 路由生效值 = state.needs_file_gen（本 update 落 state，route_after_synthesis
        # 第四条件）∧ 前置闸门（SANDBOX_ENABLED 总闸 ∧ fast_enabled ∧ shadow 非
        # True——api.md §7.4:1156 前置四开关，终审 #3 补进路由）；shadow 态路由闸门
        # 关闭，零 stage(file_gen,*) 帧零沙箱零 LLM，本落痕键为标定期唯一可见面。
        # mode 三形态落痕保真（终审 #12，api.md §2.5 mode∈{shadow,enforce} 且键
        # 可省）：灰度关（fast_enabled 非 true/节缺失）→ 省 mode 键（路由不可达，
        # 误报 enforce 会误导评测/审计计「可执行沙箱轮」）｜shadow=true → "shadow"
        # ｜灰度全开 → "enforce"（_file_gen_intent_mode）。
        intent: dict[str, Any] = {"needs": True, "kind": update.get("file_kind")}
        intent_mode = _file_gen_intent_mode(spec)
        if intent_mode is not None:
            intent["mode"] = intent_mode
        extra["file_gen_intent"] = intent
    if update.get("kb_route") and update["kb_route"] != ROUTE_FALLBACK:
        extra["kb_route"] = update["kb_route"]
    if correction_pass:
        extra["correction"] = True
    if decision_source is not None:
        extra["decision_source"] = decision_source
    emit_stage("rewrite", "done", extra=extra)
    # v1.46 HITL 手动重选留痕（api.md §7.2 v1.46）：自 done 帧后追加第二帧
    # extra.hitl={gate:'override',scope,origin:'manual_reselect',reselect_of?}——
    # 同 key 多次出现合法；不带 verdict/subqueries/gate_ms 不伪造门数据；
    # kb_gate_verdict 不置值。override 缺席零发射（G3 现状逐字节）。
    if override_errors:
        update["errors"] = [*(update.get("errors") or []), *override_errors]
    emit_override_trace(state, "rewrite")
    return update


async def _light_slim_phase(
    state: Any,
    query: str,
    query_lang: str,
    spec: Mapping[str, Any],
    mapping: Any,
    *,
    policy: Any,
    llm_timeout: float,
    budget: TurnDeadline,
    config: RunnableConfig | None,
    outcome: Any,
) -> tuple[dict[str, Any], RewriteSlimOutput, dict[str, Any]]:
    """decision 生效 verify/web 轮的 light 瘦身调用（ADR-016②）。

    减面模板渲染（零分类判据注入——判据面已迁 decision）；失败语义对齐全职责路径：
    校验失败修复回喂 1 次，仍失败/传输耗尽上抛 `_LightPhaseFailure`（调用方回退
    light 全职责路径）。safety 初判随瘦身输出产出（判定面留 light——契约 v1.33
    冻结钉注），Layer 2 门在 rewrite 主函数对瘦身输出照常判读。
    """
    chain = build_light_model(mapping if isinstance(mapping, Mapping) else None).with_structured_output(
        RewriteSlimOutput,
        method="function_calling",
        include_raw=True,
    )
    prompt_text = _with_directive_note(state, _render_prompt(state, query_lang))
    if correction_round_of(state) >= 1:
        prompt_text += _CORRECTION_FEEDBACK  # B19 纠错重写反馈（plan §4.4「带反馈重写」）
    try:
        raw = await _invoke_with_retry(
            chain,
            prompt_text,
            policy=policy,
            llm_timeout=llm_timeout,
            budget=budget,
            config=config,
        )
        slim = _extract_slim(raw, query=query)
    except (OutputParserException, ValidationError) as exc:
        # 修复回喂 1 次（§6.2 P1）：校验错误文本回喂 LLM 修复 → 仍失败回退全职责
        AgentLog(
            message=(
                f"rewrite 瘦身调用结构化输出校验失败（进修复回喂）："
                f"{type(exc).__name__}: {str(exc)[:800]}"
            ),
            graph="fast",
            node="rewrite",
        ).warning()
        repair_prompt = (
            f"{prompt_text}\n\n上一次输出未通过校验，错误信息：{exc}。"
            "请调用结构化输出工具重新提交结果，严格按 schema 填写每个字段；"
            "不要在文本回复里书写 JSON。"
        )
        try:
            slim = _extract_slim(
                await _invoke(chain, repair_prompt, timeout_s=llm_timeout, config=config),
                query=query,
            )
        except Exception as repair_exc:
            AgentLog(
                message=(
                    f"rewrite 瘦身调用修复回喂仍失败（回退 light 全职责路径）："
                    f"{type(repair_exc).__name__}: {str(repair_exc)[:200]}"
                ),
                graph="fast",
                node="rewrite",
            ).warning()
            raise _LightPhaseFailure("slim repair failed") from repair_exc
    except Exception as exc:
        # 传输类重试耗尽 → 回退 light 全职责路径（不在此降级单发——分类能力需保留）
        AgentLog(
            message=(
                f"rewrite 瘦身调用失败（回退 light 全职责路径）："
                f"{type(exc).__name__}: {str(exc)[:200]}"
            ),
            graph="fast",
            node="rewrite",
        ).warning()
        raise _LightPhaseFailure("slim transport failed") from exc

    update = _decision_slim_update(outcome, slim, spec)
    # M5 批次 2b：显式指令改走 state.memory_directive（TurnRunner 消费 save_explicit）
    # ——不再入 stage done.extra（契约未钉键；deep_planner 批次 2 修复轮同口径先例，
    # 反馈载体=done.memory_saved，§5.1）。
    # REQ-080 Phase 1：谓词与候选留痕经既有 stage extra 发布路径（api.md §7.2 v1.69）。
    return update, slim, _decision_predicate_trace(outcome, update, spec)


async def _light_full_phase(
    state: Any,
    query: str,
    query_lang: str,
    spec: Mapping[str, Any],
    mapping: Any,
    *,
    policy: Any,
    llm_timeout: float,
    budget: TurnDeadline,
    config: RunnableConfig | None,
    extra_parts: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], Any, dict[str, Any]]:
    """light 全职责路径（kill switch 关闭态 / decision 失败兜底态——现状代码路径）。

    prompt = 原五件事全量模板渲染（`_render_full_prompt`——v1.33 前现状逐字节，
    含 {{type_rules}} 判据热更面）；七字段全由 light 判定（含三分类字段与 safety
    初判）。失败语义（机制兜底/传输降级）与本函数重构前逐字节一致（kill switch
    关闭态 = 现状行为回归锁）。
    `extra_parts` 透传（shadow 轮的 decision_shadow 观测载荷随 done.extra 续留）。
    """
    chain = build_light_model(mapping if isinstance(mapping, Mapping) else None).with_structured_output(
        RewriteOutput,
        method="function_calling",
        include_raw=True,
    )
    prompt_text = _with_directive_note(state, _render_full_prompt(state, query_lang))
    if correction_round_of(state) >= 1:
        prompt_text += _CORRECTION_FEEDBACK  # B19 纠错重写反馈（plan §4.4「带反馈重写」）

    parts: dict[str, Any] = dict(extra_parts or {})
    try:
        raw = await _invoke_with_retry(
            chain,
            prompt_text,
            policy=policy,
            llm_timeout=llm_timeout,
            budget=budget,
            config=config,
        )
        parsed = _extract(raw, query=query)
        update = _success_update(parsed, spec)
        # REQ-080 Phase 1：谓词与候选留痕（四可省键——旧教形零键）
        parts.update(_rewrite_output_predicate_trace(parsed, update, spec))
        # M5 批次 2b：指令随 _success_update 进 state（extra 留档通道废止——同上注）
        return update, parsed, parts
    except (OutputParserException, ValidationError) as exc:
        # 修复回喂 1 次（§6.2 P1）：校验错误文本回喂 LLM 修复 → 仍失败走机制兜底
        AgentLog(
            message=(
                f"rewrite 结构化输出校验失败（进修复回喂）："
                f"{type(exc).__name__}: {str(exc)[:800]}"
            ),
            graph="fast",
            node="rewrite",
        ).warning()
        repair_prompt = (
            f"{prompt_text}\n\n上一次输出未通过校验，错误信息：{exc}。"
            "请调用结构化输出工具重新提交结果，严格按 schema 填写每个字段；"
            "不要在文本回复里书写 JSON。"
        )
        repaired: RewriteOutput | None
        try:
            repaired = _extract(
                await _invoke(chain, repair_prompt, timeout_s=llm_timeout, config=config),
                query=query,
            )
        except Exception as repair_exc:
            repaired = None
            # 机制兜底前最后观测点：主调用+回喂双重失败形态（2026-11-13 A 裁决埋点
            # ——41/41 兜底事故复发时此处直接给出失败原因，零埋点缺口收口）
            AgentLog(
                message=(
                    f"rewrite 修复回喂仍失败（进机制兜底，双重 LLM 调用）："
                    f"{type(repair_exc).__name__}: {str(repair_exc)[:200]}"
                ),
                graph="fast",
                node="rewrite",
            ).warning()
        if repaired is not None:
            update = _success_update(repaired, spec)
            # REQ-080 Phase 1：修复回喂成功路径同样留痕（旧教形零键）
            parts.update(_rewrite_output_predicate_trace(repaired, update, spec))
            # M5 批次 2b：修复回喂成功路径同样经 _success_update 进 state（同上注）
            return update, repaired, parts
        # 机制兜底：factoid 档 / 3 query 固定（显式常量，不经夹取，不终止）
        update = _fallback_update(
            query,
            query_type=MECHANISM_FALLBACK_QUERY_TYPE,
            count=MECHANISM_FALLBACK_QUERY_COUNT,
            reason="structured_output_invalid",
        )
        parts = {**parts, "fallback": "mechanism"}
        return update, None, parts
    except Exception as exc:
        # LLM 调用重试耗尽（传输类经 RetryPolicy + deadline 门控）→ 降级原始 query 单发
        AgentLog(
            message=(
                f"rewrite 传输失败重试耗尽（降级原始 query 单发）："
                f"{type(exc).__name__}: {str(exc)[:200]}"
            ),
            graph="fast",
            node="rewrite",
        ).warning()
        update = _fallback_update(
            query,
            query_type=TRANSPORT_FALLBACK_QUERY_TYPE,
            count=1,
            reason="llm_retry_exhausted",
        )
        parts = {**parts, "fallback": "degraded"}
        return update, None, parts
