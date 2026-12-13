"""kb_gate 门内「单 query 检索到 Top K」管线 + 多信号确定性地板（B22 批次 2 第二段）。

契约锚点：
- **抽取位置（ARCH §4.1 :485 钉注——批次 2 第一项工作）**：`app/rag/retrieval.py`
  仅单通道原语（bm25_search/vector_search/corpus_chunk_count），「检索成功→融合→
  rerank→Top K」粒度函数不存在需新建——本模块按盘点清单复用/组装路径落地：双通道
  并行（各腿自持 `kb.dual_channel_timeout_s` 包络，kb_search 修订注 5 同型）→
  `_candidate_from_row`（kb_search 共享形态）→ `filter_candidates`（B15 顺序锁，
  drop 条目不计命中）→ `rrf_fuse_kb`（merge_dedupe 纯函数直用，rrf_k/kb_fuse_top_k/
  type_weights 按题型）→ rerank → Top K。门节点（批次 2 节点段）挂图消费；kb_search
  现路径**不动**（G3 存量逐字节）。
- **A3 硬约束（批次 0 探针 §4 实证）**：`rerank_via_gateway` 对空 documents 无前置
  守卫（网关 400 → RuntimeError）——门内 RRF 融合结果为空时**跳过 rerank 直接判空**，
  不得裸调（nacos-config.md §3 kb节×B22 增注②）。零命中判定取在 rerank 之前的
  召回层（rerank 对非空输入恒返回非空分数集，零命中语义只能在召回层成立）。
- **OQ-10**：门内只 rerank 预览所需少量条目（preview_rerank_cap=preview_count，
  减小门内 n 次 rerank 开销——nacos §3 kb节×B22 增注①）。
- **多信号确定性地板（nacos §3 hitl.noise_floor；R29 权重上调缓解）**：向量相似度
  腿主防线 + rerank 分腿**与组合**——两腿均判空才算该子问题视同空；判定零 LLM；
  缺省（enabled=false + 双阈值 0.0）= 行为等价「不设」（OQ-17 缺省态）；阈值 0.0
  的腿不激活（沿 kb.route.min_top1_score「0=门条件关闭」语义，nacos §3 v1.49）；
  A2 病态 query 防线（批次 0 探针 §4：纯标点 rerank 分反高于真实 0.499 vs 0.368）
  ——向量腿为主防线，组合可地板「高 rerank 分但低向量相似度」的病态子问题。
- **失效方向纪律（plan §4.0 五原则 / R38）**：通道全败=channel_failed（「不知道」
  ≠「没有」——调用方回落现状 hybrid，不判无）；部分通道成功照常参与判定；
  rerank 失败=异常上抛（异常与空结果在类型上分开，绝不落「空列表」分支被解释成
  零命中）；地板永不把非空候选变空除非两腿激活且均判空（缺省回落=不判无→现状口径）。
- **专名字面验证腿（REQ-071 A 段；nacos §3 `hitl.literal_vet` v1.59 / api §7.4
  v1.53 / data-model §1.20 v1.32）**：`enabled=true` 时逐子问题探测专名 term
  （`kb_literal_vet.extract_proper_terms`——只看该子问题自身文本），一轮合并一次
  pg 字面验证（`KbRetriever.literal_exists_batch`，ready 门 + user_id + 1s 超时）；
  `absent`（≥1 term 且全未命中）→ 该子问题视同空（**与 noise_floor 为 OR 关系**）；
  `present`/`unknown`（零 term/通道失败/超时）零行为面——**unknown 永不判空**。
  `enabled=false` 或子节缺失=零探测零查询零新键（G3 现状逐字节）。
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from time import perf_counter
from typing import Any, get_args

import asyncio
import math
import re

from langchain_core.runnables import RunnableConfig
from langgraph.types import Send

from app.agent.graphs.signals import emit_stage
from app.agent.guards import TurnCanceledSignal, ensure_not_canceled
from app.agent.nodes.hitl_override import override_scope_of
from app.agent.nodes.fuse_rerank import (
    MODEL_MAPPING_CONFIG,
    rerank_document_for,
    rerank_input_params,
    rerank_via_gateway,
)
from app.agent.nodes.kb_literal_vet import (
    LITERAL_VET_TIMEOUT_S,
    STEP1_ASCII_MIN_LEN,
    STEP1_ASCII_RE,
    LiteralVetOutcome,
    ascii_form_pattern,
    entry_haystack,
    extract_proper_terms,
    is_ascii_term,
    literal_entry_hits,
    literal_vet_outcome,
)
from app.agent.nodes.kb_search import _candidate_from_row, attach_image_descriptors
from app.agent.nodes.merge_dedupe import (
    LiteralBoostParams,
    MergeQualityParams,
    merge_quality_params,
    rrf_fuse_kb,
)
from app.agent.safety.content_guard import ContentGuardConfig, filter_candidates
from app.agent.safety.config import load_content_guard_config
from app.agent.state import QueryType
from app.core.logger import AgentLog
from app.db.models.approval import GATE_PAYLOAD_SCHEMA_VERSION
from app.rag.retrieval import KbRetriever, kb_available, kb_channels_enabled

__all__ = [
    "GATE_CONCURRENCY_LIMIT",
    "GateQueryResult",
    "ZONE_GRAY",
    "ZONE_LOW",
    "ZONE_NO_HIT",
    "ZONE_PURE",
    "approval_wait",
    "deep_hitl_gate_armed",
    "deep_kb_gate",
    "deep_route_after_gate",
    "deep_route_after_planner",
    "deep_route_by_approval",
    "evaluate_noise_floor",
    "hitl_gate_armed",
    "kb_gate",
    "literal_hit_in_entries",
    "retrieve_top_k_single_query",
    "round_zone_of",
    "route_after_gate",
    "route_by_approval",
    "zone_of",
]

#: RRF 分轴通道序（rrf_fuse_kb weights=[bm25_w, vec_w] 契约形态的兜底档）
_DEFAULT_WEIGHTS: tuple[float, float] = (0.5, 0.5)

#: 门内逐子问题并发上限（约束⑤：对齐 kb_search Send×N 量级——type_query_map 夹取
#: 上限 4，ARCH §4.1 :484「量级 ≤4」；rewrite 子问题数由夹取保证 ≤4，信号量兜底）
GATE_CONCURRENCY_LIMIT = 4

#: 门前置缺省跳过题型（hitl.skip_query_types 缺省值——spec 缺键回落，与 validator
#: 种子同值；「不进门」≠web 直达，走现状 hybrid，hitl-OQ-15）
_DEFAULT_SKIP_QUERY_TYPES: tuple[str, ...] = ("navigational", "temporal")


@dataclass(frozen=True)
class GateQueryResult:
    """单子问题门内检索结果（判定树消费面 + 预览/留痕投影源）。

    - status：`ok`（至少一路启用通道成功——含零命中）/ `channel_failed`（全部启用
      通道失败——「不知道」，调用方回落现状 hybrid 不判无）；
    - entries：RRF 融合后的 Top K 全序（≤kb_fuse_top_k；floored 时清空——地板语义
      「该子问题视同空」）；
    - preview_entries：rerank 分降序的预览子集（≤preview_rerank_cap，附 rerank_score
      内部键——SSE previews 下发时由门节点剥除，分数不下发契约 api.md §7.2）；
    - top_k_count：判定面条目数（floored → 0；hits_summary.subqueries[].top_k_count）；
    - top1_vector_sim / top1_rerank：地板两腿输入与 hits_summary.top1_score 留痕源
      （rerank 未跑/失败为 None；shadow 期记录分布供噪声地板标定，hitl-OQ-17）；
    - literal_vet / literal_term_count：专名字面验证观测面（REQ-071 A 段——
      `present|absent|unknown` + 探测 term 数，**不落 term 原文**）。None=该轮未跑
      字面验证（`hitl.literal_vet.enabled=false`/子节缺失——键省略，G3）；absent
      时本结果已按「该子问题视同空」清空（与 floor 同一出口，OR 关系）；
    - filter_errors：B15 注入过滤留痕（透传进门轮 errors[]，非降级）。
    """

    status: str
    entries: list[dict[str, Any]] = field(default_factory=list)
    preview_entries: list[dict[str, Any]] = field(default_factory=list)
    floored: bool = False
    top_k_count: int = 0
    top1_vector_sim: float | None = None
    top1_rerank: float | None = None
    filter_errors: list[dict[str, Any]] = field(default_factory=list)
    literal_vet: str | None = None
    literal_term_count: int | None = None


def evaluate_noise_floor(
    *,
    floor_enabled: bool,
    vector_sim_min: float,
    rerank_top1_min: float,
    vector_channel_enabled: bool,
    vector_top1_sim: float | None,
    rerank_top1: float | None,
) -> bool:
    """多信号确定性地板判定（纯函数零 LLM——nacos §3 hitl.noise_floor 语义）。

    - 地板总闸：`floor_enabled` 非 True 恒 False（缺省回落=不判无→现状口径）；
    - 腿激活条件：向量腿 = `vector_sim_min > 0 ∧ 向量通道启用`；rerank 腿 =
      `rerank_top1_min > 0`——阈值 0.0 的腿不激活（沿 kb.route.min_top1_score
      「0=门条件关闭」语义；**与组合要求两腿均激活**，单腿配置不构成地板——防
      「enabled=true+双阈值 0.0」把全部子问题地板掉的灾难态）；
    - 腿判空：向量腿 = 向量零召回（top1 None——真实检索「什么都没有」）∨ top1 <
      阈值；rerank 腿 = top1 非 None ∧ top1 < 阈值（rerank 未产分=None 是管道缺口
      而非证据——原则 3「检索失败不是零命中」，不判空）；
    - 判定 = 两腿均激活 ∧ 均判空。
    """
    if floor_enabled is not True:
        return False
    vector_leg_active = vector_sim_min > 0 and vector_channel_enabled
    rerank_leg_active = rerank_top1_min > 0
    if not (vector_leg_active and rerank_leg_active):
        return False
    vector_leg_empty = vector_top1_sim is None or vector_top1_sim < vector_sim_min
    rerank_leg_empty = rerank_top1 is not None and rerank_top1 < rerank_top1_min
    return vector_leg_empty and rerank_leg_empty


def _floor_params(noise_floor: Mapping[str, Any] | None) -> tuple[bool, float, float]:
    """hitl.noise_floor 键族安全读取（严格布尔+阈值域守卫——validator 拒收之外的
    运行面第二道防线；畸形回落缺省=不设）。返回 (enabled, vector_sim_min,
    rerank_top1_min)。"""
    section = noise_floor if isinstance(noise_floor, Mapping) else {}
    enabled = section.get("enabled") is True  # 严格布尔读法（kb_channels_enabled 同判）

    def _threshold(key: str) -> float:
        value = section.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 0.0
        value = float(value)
        return value if 0.0 <= value <= 1.0 else 0.0

    return enabled, _threshold("vector_sim_min"), _threshold("rerank_top1_min")


def _literal_vet_params(
    section: Mapping[str, Any] | None,
) -> tuple[bool, tuple[str, ...]]:
    """`hitl.literal_vet` 键族安全读取（严格布尔 + stoplist 域守卫——validator 拒收
    之外的运行面第二道防线；畸形回落缺省=不验证）。返回 (enabled, stoplist)。"""
    if not isinstance(section, Mapping):
        return False, ()
    enabled = section.get("enabled") is True  # 严格布尔读法（_floor_params 同判）
    raw = section.get("stoplist")
    stoplist: list[str] = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, str) and 2 <= len(item) <= 64:
                stoplist.append(item)
    return enabled, tuple(stoplist)


def _literal_observations(
    outcome: LiteralVetOutcome | None,
) -> tuple[str | None, int | None]:
    """字面验证观测键投影（None=未启用——键省略，不置 null 不伪造）。"""
    if outcome is None:
        return None, None
    return outcome.state, outcome.term_count


def _literal_boost_params(kb_section: Mapping[str, Any]) -> tuple[bool, str]:
    """§3 v1.68 `kb.literal_boost` 两键安全读取（REQ-074 W3；validator 拒收之外的
    运行面第二道防线——畸形回落缺省 false/demote=现状逐字节）。返回 (enabled,
    action)：enabled 严格布尔（is True）；action 枚举 demote|drop（枚举外回落
    demote）。"""
    section = kb_section.get("literal_boost") if isinstance(kb_section, Mapping) else None
    if not isinstance(section, Mapping):
        return False, "demote"
    enabled = section.get("enabled") is True
    raw_action = section.get("action")
    action = raw_action if raw_action in ("demote", "drop") else "demote"
    return enabled, action


# ---- 门三段置信带路由（REQ-073/A59，v1.64；zone-OQ-01~14）----
#
# 判定零 LLM：分区纯函数（zone_of/round_zone_of）+ step1 片段级字面命中纯函数
# （literal_hit_in_entries）+ step2 加宽召回复用既有 retrieve_top_k_single_query 管线。
# 轴固定 rerank_top1、不设轴键（zone-OQ-01）；与 noise_floor 并存不替换（地板仍是
# 「该子问题视同空」的唯一清空机制、低带下界=「未被地板清空」）。
#
# 2026-12-09 修复轮用户裁决（覆盖方案原文）：
# ①阶梯只在灰带跑——`[gray_min, pure_kb_min)` 进阶梯；low 带（`[noise_floor,
#   gray_min)`）不进阶梯、直接弹窗（安全审计 P1 低带无分数前提的字面升格=fail-open）；
# ②轮级聚合保守化——pure 直答仅当全部子问题 zone=pure；任一非 pure → 整轮弹窗
#   （审计落各子题 zone 原值）。

ZONE_PURE = "pure"
ZONE_GRAY = "gray"
ZONE_LOW = "low"
ZONE_NO_HIT = "no_hit"
#: 子问题被地板/字面 absent/阶梯降格清空时占位（不参与轮级分区判定）
_ZONE_EMPTY = "empty"

_ZONE_RANK: dict[str, int] = {ZONE_LOW: 0, ZONE_GRAY: 1, ZONE_PURE: 2}

#: 升级阶梯总包络（秒；**代码常量非 Nacos 键**——P2-7 修复轮：阶梯整体受同一
#: `asyncio.timeout` 包络，超时=各灰带子问题维持 gray→弹窗；R57 的 ≤3s 验证面
#: 挂审计 `zones.ladder_ms`）。灰带子问题并发执行（gather），上界与子题数解耦。
LADDER_TIMEOUT_S = 3.0

#: step1 片段级字面命中积木已迁 kb_literal_vet（REQ-074 W3——kb_gate 与 merge_dedupe
#: 融合段两消费面共用单一事实源；私有名保留为别名=既有调用面零改动）
_STEP1_ASCII_MIN_LEN = STEP1_ASCII_MIN_LEN
_STEP1_ASCII_RE = STEP1_ASCII_RE


@dataclass(frozen=True)
class _ZonesConfig:
    """hitl.zones 键族安全读取结果（validator 拒收之外的运行面第二道防线）。

    `enabled=False` = 判定树退化现状二值逐字节（审计 payload 整键省略 zones）。
    `ladder_*` 仅 enabled 时有意义；ladder 子节缺失按内嵌缺省（enabled=True/2/20）。
    `noise_floor_rerank`（2026-12-09 用户裁决 step2 降格拆分）= 阶梯降格判定线：
    step2 扩档后新 rerank top1 `< 本值` → 降格视同空；`[本值, gray_min)` → 维持
    gray→弹窗。取 `hitl.noise_floor.rerank_top1_min`（地板 rerank 腿阈值），
    **仅地板启用且阈值 > 0 时生效，否则 0.0=无「地板之下」概念**（低分一律维持
    gray→弹窗——「0~floor 仍有概率，要问用户」）。
    `vector_pure_min`（v1.65 双轴向量门）= pure 判定的第二必要条件：仅当
    `rerank_top1 ≥ pure_kb_min ∧ 向量 top1 ≥ 本值` 才判 pure；缺键缺省 0.70
    （种子值——**不做缺键退单轴**，键在节里缺失时运行面取种子）。**阶梯升格路径**：
    step1 字面命中同样须向量确认（REQ-074 修复轮 P2-3——`_vector_confirms_pure`
    前提；sim 缺失/未达线 → 不升格、静默退化到 step2 扩档，step2 加宽重排按双轴
    重判仍可把灰带升 pure——契约 zones.ladder v1.66 形态注 / R55 观测面）。
    """

    enabled: bool
    pure_kb_min: float
    gray_min: float
    ladder_enabled: bool
    widen_top_k_mult: int
    widen_rerank_cap: int
    noise_floor_rerank: float = 0.0
    vector_pure_min: float = 0.70


def _zones_params(
    section: Mapping[str, Any] | None,
    *,
    noise_floor: Mapping[str, Any] | None = None,
) -> _ZonesConfig:
    """`hitl.zones` 键族安全读取（严格布尔 + 阈值值域 + 地板一致性守卫）。

    畸形（非 Mapping / pure_kb_min 越界 / gray_min 越界 / vector_pure_min 越界）→
    `enabled=False` 回落缺省=行为等价「不设」（validator 硬拒收之外的运行面第二道
    防线，最坏失效方向=不生效）。**v1.66 二元化：`gray_min` 与 `pure_kb_min` 的
    大小关系合法不受限**——原「gray≥pure → 整节失效」分支已撤销（双轴判定树天然
    兼容，保留会使标定运行点 0.42/0.80 在运行面静默退化为二值门）。**OQ-11 运行面
    第二道防线（P2-10）**：地板 rerank 腿激活（`noise_floor.enabled=true ∧
    rerank_top1_min > 0`）且阈值 ≥ `gray_min` → zones 整节失效（该配置会让灰区被
    地板静默清空成 no_hit=最坏失效方向）；地板关闭时同一阈值无意义、不触发。
    `vector_pure_min` 缺键=0.70 种子值（v1.65 双轴——键在节里缺失时取缺省，不退回
    单轴）。
    """
    sec = section if isinstance(section, Mapping) else {}
    enabled = sec.get("enabled") is True

    def _threshold(key: str, default: float) -> tuple[float, bool]:
        """返回 (值, 是否畸形)。缺席=用缺省且非畸形；在场但越界/非数值=畸形。"""
        if key not in sec:
            return default, False
        value = sec.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return default, True
        value = float(value)
        if not (0.0 < value <= 1.0):
            return default, True
        return value, False

    pure, pure_bad = _threshold("pure_kb_min", 0.95)
    gray, gray_bad = _threshold("gray_min", 0.80)
    vector_pure, vector_pure_bad = _threshold("vector_pure_min", 0.70)
    if pure_bad or gray_bad or vector_pure_bad:
        # 运行面第二道防线：畸形态整节失效（阈值不可信→不启用分区，最坏失效方向）
        # v1.66：gray≥pure 不再计入畸形（大小关系合法不受限）
        return _ZonesConfig(
            enabled=False,
            pure_kb_min=0.95,
            gray_min=0.80,
            ladder_enabled=True,
            widen_top_k_mult=2,
            widen_rerank_cap=20,
            noise_floor_rerank=0.0,
            vector_pure_min=0.70,
        )
    # 阶梯降格判定线（2026-12-09 用户裁决 step2 降格拆分）：地板启用且 rerank 腿
    # 阈值 > 0 时取该阈值；否则 0.0=不设降格下界（低分一律维持 gray→弹窗）
    floor_enabled, _floor_vec, floor_rerank = _floor_params(noise_floor)
    noise_floor_rerank = (
        floor_rerank if (floor_enabled and floor_rerank > 0) else 0.0
    )
    # OQ-11 运行面第二道防线：地板吞灰区（validator 硬拒收之外的纵深兜底）
    if enabled and floor_enabled and floor_rerank > 0 and floor_rerank >= gray:
        AgentLog(
            message=(
                "hitl.zones 运行面守卫：noise_floor.rerank_top1_min ≥ gray_min——"
                "分区整节失效（防地板吞灰区）"
            ),
            graph="kb_gate",
            node="kb_gate",
        ).warning()
        return _ZonesConfig(
            enabled=False,
            pure_kb_min=pure,
            gray_min=gray,
            ladder_enabled=True,
            widen_top_k_mult=2,
            widen_rerank_cap=20,
            noise_floor_rerank=0.0,
            vector_pure_min=0.70,
        )
    ladder = sec.get("ladder")
    ladder = ladder if isinstance(ladder, Mapping) else {}
    # 严格布尔读法：仅显式 False 关闭（缺省 true——zones 开时缺省开）
    ladder_enabled = ladder.get("enabled") is not False
    mult_raw = ladder.get("widen_top_k_mult")
    mult = (
        int(mult_raw)
        if isinstance(mult_raw, int) and not isinstance(mult_raw, bool) and 2 <= mult_raw <= 4
        else 2
    )
    cap_raw = ladder.get("widen_rerank_cap")
    cap = (
        int(cap_raw)
        if isinstance(cap_raw, int) and not isinstance(cap_raw, bool) and 1 <= cap_raw <= 30
        else 20
    )
    return _ZonesConfig(
        enabled,
        pure,
        gray,
        ladder_enabled,
        mult,
        cap,
        noise_floor_rerank,
        vector_pure,
    )


def zone_of(
    top1_rerank: float | None,
    *,
    pure_kb_min: float,
    gray_min: float,
    top1_vector_sim: float | None = None,
    vector_pure_min: float | None = None,
) -> str:
    """单子问题分区标签（纯函数零 LLM；v1.65 双轴：rerank 带 × 向量门）。

    **双轴形态**（传入 `vector_pure_min` 时，v1.65 生产路径）：
    - `top1_rerank ≥ pure_kb_min` **且** 向量 top1 有限且 `≥ vector_pure_min` →
      `pure`（严格 AND 合取——直答是系统静默选 KB，缺一路证据不直答）；
    - rerank 达 pure 线但向量不足/缺分（None/NaN/INF=管道缺口）→ `gray`（弹窗）；
    - `≥ gray_min`（且 < pure）→ `gray`（**仅 gray_min < pure_kb_min 时可达**；
      gray≥pure 形态（v1.66 运行点 0.42/0.80）下灰带=「达线向量不足」单一来源）；
      其余 → `low`（低带不进阶梯，2026-12-09 用户裁决①的 fail-open 守卫不变）。
    **单轴回退形态**（`vector_pure_min is None`——历史/纯函数直调）：pure 只看
    rerank ≥ pure_kb_min 的旧三段判定逐字节不变。
    非有限 rerank（NaN/INF）防御归 low（GateQueryResult.top1_rerank 已滤非有限，
    双保险）；`top1_rerank=None` 归 low（「管道缺口不是零命中」）。
    """
    if top1_rerank is None:
        return ZONE_LOW
    value = float(top1_rerank)
    if not math.isfinite(value):
        return ZONE_LOW
    if value >= pure_kb_min:
        if vector_pure_min is None:
            return ZONE_PURE
        if _vector_confirms_pure(top1_vector_sim, vector_pure_min):
            return ZONE_PURE
        return ZONE_GRAY
    if value >= gray_min:
        return ZONE_GRAY
    return ZONE_LOW


def _vector_confirms_pure(
    top1_vector_sim: float | None, vector_pure_min: float
) -> bool:
    """双轴向量门（v1.65）：向量 top1 在场 ∧ 有限 ∧ ≥ 门限 → pure 的向量必要条件。

    缺分（None）/非有限（NaN/INF）=向量腿管道缺口——**不确认**（走 gray 弹窗，
    多问一次而不静默直答）；布尔/非数值形态防御性拒认（运行面已由 config 读取侧
    守卫，此处为纯函数双保险）。
    """
    if top1_vector_sim is None:
        return False
    if isinstance(top1_vector_sim, bool) or not isinstance(
        top1_vector_sim, (int, float)
    ):
        return False
    value = float(top1_vector_sim)
    if not math.isfinite(value):
        return False
    return value >= vector_pure_min


def round_zone_of(zones: Sequence[str]) -> str:
    """轮级分区（**保守聚合**，2026-12-09 用户裁决②——取代「一通全通」取最高者）。

    - **全部子问题 pure** → `pure`（唯一的静默直答形态）；
    - **全空** → `no_hit`；
    - 含 gray 子问题 → `gray`；
    - 其余（含 low / pure 与 low·empty 混杂）→ `low`。
    行为映射：pure→pure_kb 直答 / no_hit→web 直达 / gray·low→弹窗（任一非 pure
    子问题都要问用户——审计各子题 zone 原值，分析器按 gray+low 汇总弹窗分子）。
    """
    known = [zone for zone in zones if zone in _ZONE_RANK]
    if not known:
        return ZONE_NO_HIT
    if len(known) == len(zones) and all(zone == ZONE_PURE for zone in known):
        return ZONE_PURE
    if ZONE_GRAY in known:
        return ZONE_GRAY
    return ZONE_LOW


def _entry_haystack(entry: Mapping[str, Any]) -> str:
    """条目匹配文本（单一事实源迁 kb_literal_vet.entry_haystack——REQ-074 W3）。"""
    return entry_haystack(entry)


def _is_ascii_term(term: str) -> bool:
    """纯 ASCII term 判定（单一事实源迁 kb_literal_vet.is_ascii_term）。"""
    return is_ascii_term(term)


def _ascii_form_pattern(form: str) -> re.Pattern[str]:
    """ASCII 匹配形整词边界正则（单一事实源迁 kb_literal_vet.ascii_form_pattern）。"""
    return ascii_form_pattern(form)


def literal_hit_in_entries(
    terms: Sequence[str], entries: Sequence[Mapping[str, Any]]
) -> bool:
    """step1 片段级字面命中（纯函数零 IO 零 LLM；zone-OQ-02 推荐形态）。

    该子问题专名 term 的任一匹配形（原形/空格形/压扁形，经 `literal_match_forms`
    派生并 NFKC+casefold）出现在传入条目（**rerank 后 preview 子集**——评审 P1-1
    命中面收窄）的 content/title/heading 文本里即命中。零 term=miss。

    **匹配硬化（评审 P1-1）**：纯 ASCII 字母数字 term 走整词边界匹配（`\\b` 等价
    自定义 lookaround，避免 `"AI"` 命中 `said`/`main` 的假阳性）且最短 4 字符（≤3
    字符 ASCII term 不参与 step1）；中文/混合 term 维持子串匹配（中文无词边界，
    `extract_proper_terms` 已注记无引号专名探测盲区）。**不依赖
    `hitl.literal_vet.enabled`**（阶梯自持，zone-OQ-03）。

    **REQ-074 W3 逐条目重构**：原「条目拼接后单 bool」改为 `literal_entry_hits`
    逐条目判定后按任一条目命中接线（消费面语义不变——拼接 `\\n` 分隔本就阻断跨
    条目边界匹配，逐条目归一仅消除拼接形态的退化歧义）；逐条目粒度同时服务
    `kb.literal_boost` 融合段 demote/drop（kb_gate 与 merge_dedupe 单一事实源）。
    """
    return any(literal_entry_hits(terms, entries))


@dataclass(frozen=True)
class _ZonesJudgement:
    """三段置信带判定结果（fast/deep 两门共享形态，REQ-073/A59）。

    - `results`：答案候选（step2 扩档升格/仍灰的子问题已换扩档条目——zone-OQ-04）；
    - `final_zones` / `zone_srcs`：阶梯后逐子问题分区与来源（base|literal|widen|
      widen_drop；被清空子问题 zone_src=widen_drop、不进 audit zone 键）；
    - `round_before` / `round_after`：阶梯前后轮级分区（**保守聚合**——全部 pure 才
      pure、全空 no_hit、含 gray→gray、其余 low；2026-12-09 用户裁决②）；
    - `block`：审计 payload.zones 快照（enabled/阈值/zone/zone_before/ladder/
      ladder_ms[/score]——与 fast v1.39 契约形态逐键同构）。
    """

    results: list[GateQueryResult]
    final_zones: list[str]
    zone_srcs: list[str]
    round_before: str
    round_after: str
    block: dict[str, Any]


async def _evaluate_zones_ladder(
    *,
    results: Sequence[GateQueryResult],
    queries: Sequence[str],
    zones_cfg: _ZonesConfig,
    widen_pass: Callable[[int, str], Awaitable[GateQueryResult]],
    node_label: str,
    graph: str,
    stoplist: Sequence[str] = (),
) -> _ZonesJudgement:
    """三段置信带判定 + 零 LLM 升级阶梯（fast/deep 共享——两门语义逐键同构）。

    判定零 LLM（ADR-019 决策②）：分区纯函数（zone_of/round_zone_of）+ step1 片段级
    字面命中（literal_hit_in_entries）；step2 由调用方注入加宽检索闭包（首轮同参 +
    per_query_top_k×mult + rerank 截取同步放宽——zone-OQ-04）。`node_label`/`graph`
    仅用于阶梯失败日志（fast="kb_gate"/"fast"、deep="deep_kb_gate"/"deep"），
    判定与留痕形态零差异；`stoplist` 与 `_run_literal_vet` 同源（`hitl.literal_vet.
    stoplist`——P2-9）。

    **阶梯只在灰带跑（2026-12-09 用户裁决①，修复轮 P1-1）**：只有灰带子问题进阶梯
    （gray 带两种来源：rerank 达 pure 线但向量不足；或 gray_min<pure_kb_min 时落
    `[gray_min, pure_kb_min)`——v1.66 二元化下后者仅在 gray<pure 形态存在）；low 带
    **不进阶梯**、直接弹窗（安全审计 P1：低带无分数前提的字面升格=空前提 fail-open，
    不得发生）。
    轮级行为按保守聚合（用户裁决②）：全部 pure 才直答，任一非 pure → 弹窗。

    **step2 降格拆分（2026-12-09 用户裁决，微修复）**：灰带子问题扩档后新 top1
    不再「< gray_min 一律降格视同空」，而按地板拆两段——`< zones_cfg.
    noise_floor_rerank`（地板 rerank 腿阈值之下）→ 降格视同空（轮级全空→web_only
    直达）；`[noise_floor_rerank, gray_min)` → **维持 gray→弹窗**（扩档已给 KB
    第二次机会，仍高于地板=还有概率，问用户）。地板关闭/阈值 0.0 → 无降格下界
    （低分一律维持弹窗，最坏方向仍是多问一次）。

    失败方向纪律（zone-OQ-09/R55~R57）：step1 纯函数无失败面（零 term=miss）；
    step2 异常/通道失败 → 该子问题维持灰带（升级为弹窗——不降格、不判无）；
    阶梯**总包络** `LADDER_TIMEOUT_S` 超时 → 全部灰带子问题维持原分区（→ 弹窗）。
    任一失败只会**多弹一次窗**，不会静默选 KB 或静默跳过 KB。

    **v1.65 双轴**：分区经 `zone_of(..., top1_vector_sim=..., vector_pure_min=...)`
    （fast/deep 同源）——pure = rerank ≥ pure_kb_min **∧** 向量 ≥ vector_pure_min；
    rerank 达 pure 线但向量门不足/缺分 → gray 弹窗。step2 扩档同样按双轴重判
    （扩档向量腿照常检索，`top1_vector_sim` 随 widen 结果携带）；step2 降格下界
    （`noise_floor_rerank`）与低带不进阶梯的守卫均不变。

    **step1 升格加向量前提（REQ-074 修复轮 P2-3 / P2-A 用户裁决）**：step1 字面
    命中不再单独升 pure——须 `_vector_confirms_pure(top1_vector_sim,
    vector_pure_min)` 同时成立（双轴运行点下 step1 曾是唯一的向量门旁路；W3
    literal_boost 翻键后 demote/drop 会把字面命中卡前置进 preview 窗、使
    literal_hit 近乎恒真，系统性放大该旁路）。**sim 缺失（None）→ 不升格**（保守
    方向）——向量腿静默退化到 step2 扩档（step2 自身按双轴重判，通道可用时仍能
    升 pure）。挡下时审计 `ladder.step1="vector_blocked"`（与 hit/miss 并列的加值，
    既有键集不变——analyze_hitl_shadow.py 按值计数只读兼容，用于统计挡下率）。
    """
    started = perf_counter()
    base_zones: list[str] = [
        _ZONE_EMPTY
        if result.top_k_count == 0
        else zone_of(
            result.top1_rerank,
            pure_kb_min=zones_cfg.pure_kb_min,
            gray_min=zones_cfg.gray_min,
            top1_vector_sim=result.top1_vector_sim,
            vector_pure_min=zones_cfg.vector_pure_min,
        )
        for result in results
    ]
    final_zones: list[str] = list(base_zones)
    zone_srcs: list[str] = ["base"] * len(results)
    enriched_results: list[GateQueryResult] = list(results)
    step1_any_hit = False
    step1_any_vector_blocked = False  # P2-3：字面命中但向量门挡下（可区分 trace）
    step2_outcomes: list[str] = []
    # 灰带子问题（阶梯唯一作用域——用户裁决①）；并发执行（P2-7）
    gray_indices = [
        idx for idx, zone in enumerate(base_zones) if zone == ZONE_GRAY
    ]

    async def _ladder_one(idx: int) -> tuple[int, str, str, GateQueryResult | None]:
        """单子问题阶梯：step1 命中且向量确认即升 pure，否则 step2 扩档。返回
        (idx, step1, step2, widened)；step2 失败/通道失败返回 failed。

        **REQ-074 修复轮 P2-3（P2-A 用户裁决）**：step1 升格加向量前提——
        `literal_hit ∧ _vector_confirms_pure(top1_vector_sim, vector_pure_min)` 才
        升 pure；向量门挡下（sim < min）/向量腿缺失（sim=None）→ **不升格**（保守
        方向，落 step2 扩档；step1 静默退化、step2 仍可用）。step1 取值域
        `hit | miss | vector_blocked`（`vector_blocked`=字面命中但向量门挡下，
        供 analyze_hitl_shadow.py 统计挡下率——加值不改既有键）。
        """
        terms = extract_proper_terms(str(queries[idx]), stoplist=stoplist)
        # 命中面=rerank 后 preview 子集（评审 P1-1：收窄到与答案供给同批条目）
        step1_trace = "miss"
        if literal_hit_in_entries(terms, results[idx].preview_entries):
            if _vector_confirms_pure(
                results[idx].top1_vector_sim, zones_cfg.vector_pure_min
            ):
                return idx, "hit", "skipped", None
            # 字面命中但向量前提不成立：升格被挡，走 step2（与 miss 同一出口，
            # 仅审计 trace 可区分——不改变 step2 行为面）
            step1_trace = "vector_blocked"
        try:
            widened = await widen_pass(idx, str(queries[idx]))
        except Exception as exc:  # noqa: BLE001 —— 阶梯失败=升弹窗（多弹一次窗）
            # TimeoutError 与其它异常同族处置：step2 失败=维持灰带→弹窗（不降格、
            # 不判无——「不知道」≠「没有」，评审 P3-3 认可语义）。
            AgentLog(
                message=(
                    f"{node_label} 阶梯 step2 扩档失败维持灰带（升级为弹窗）："
                    f"{type(exc).__name__}"
                ),
                graph=graph,
                node="kb_gate",
            ).warning()
            return idx, step1_trace, "failed", None
        if widened.status == "channel_failed":
            return idx, step1_trace, "failed", None
        if widened.top_k_count == 0:
            new_zone = _ZONE_EMPTY
        elif widened.top1_rerank is None:
            # 管道缺口不是零命中（原则 3）：扩档有候选但 rerank 未产分→维持 gray→弹窗
            new_zone = ZONE_GRAY
        else:
            new_zone = zone_of(
                widened.top1_rerank,
                pure_kb_min=zones_cfg.pure_kb_min,
                gray_min=zones_cfg.gray_min,
                top1_vector_sim=widened.top1_vector_sim,
                vector_pure_min=zones_cfg.vector_pure_min,
            )
        if new_zone == ZONE_PURE:
            return idx, step1_trace, "upgraded", widened
        if new_zone == _ZONE_EMPTY:
            # 扩档零命中/被地板清空 → 视同空
            return idx, step1_trace, "dropped", None
        # ZONE_LOW：2026-12-09 用户裁决 step2 降格拆分——只看 rerank top1（zone-OQ-10，
        # 不要求向量腿同判）：`< noise_floor_rerank`（地板之下）→ 降格视同空；
        # `[noise_floor_rerank, gray_min)` → 维持 gray→弹窗（扩档已给 KB 第二次机会，
        # 仍高于地板=还有概率，问用户）。地板关闭/阈值 0.0 → 无降格下界（一律弹窗）。
        if (
            widened.top1_rerank is not None
            and widened.top1_rerank < zones_cfg.noise_floor_rerank
        ):
            return idx, step1_trace, "dropped", None
        return idx, step1_trace, "stayed", widened  # [floor, gray) → 维持弹窗

    if zones_cfg.ladder_enabled and gray_indices:
        try:
            async with asyncio.timeout(LADDER_TIMEOUT_S):
                ladder_outcomes = await asyncio.gather(
                    *(_ladder_one(idx) for idx in gray_indices)
                )
        except TimeoutError:
            # 总包络超时=各灰带子问题维持原分区→弹窗（保守方向；部分已完成结果
            # 一并丢弃——宁可多弹一次窗，不静默选 KB）
            AgentLog(
                message=(
                    f"{node_label} 阶梯总包络超时（{LADDER_TIMEOUT_S}s）——"
                    "灰带子问题维持原分区→弹窗"
                ),
                graph=graph,
                node="kb_gate",
            ).warning()
            step2_outcomes.append("failed")
            ladder_outcomes = []
        for idx, step1_trace, step2_trace, widened in ladder_outcomes:
            if step1_trace == "hit":
                final_zones[idx] = ZONE_PURE
                zone_srcs[idx] = "literal"
                step1_any_hit = True
                continue
            if step1_trace == "vector_blocked":
                step1_any_vector_blocked = True
            if step2_trace == "upgraded" and widened is not None:
                final_zones[idx] = ZONE_PURE
                zone_srcs[idx] = "widen"
                enriched_results[idx] = widened  # 答案候选换扩档条目（zone-OQ-04）
                step2_outcomes.append("upgraded")
            elif step2_trace == "dropped":
                final_zones[idx] = _ZONE_EMPTY
                zone_srcs[idx] = "widen_drop"
                step2_outcomes.append("dropped")
            elif step2_trace == "stayed" and widened is not None:
                final_zones[idx] = ZONE_GRAY
                zone_srcs[idx] = "widen"
                enriched_results[idx] = widened
                step2_outcomes.append("stayed")
            elif step2_trace == "failed":
                step2_outcomes.append("failed")

    round_before = round_zone_of(base_zones)
    round_after = round_zone_of(final_zones)
    # 阶梯漏斗留痕（审计 payload.ladder）：step1 hit/miss/off；step2 优先级
    # upgraded>dropped>stayed>failed>skipped（skipped=有灰带但全部 step1 命中/无需
    # step2）。**off=阶梯未执行**（ladder.enabled=false 或本轮无灰带子问题——用户
    # 裁决①后 low 带不进阶梯，此时 zone_before 可判别原因）。
    if not zones_cfg.ladder_enabled or not gray_indices:
        step1_trace, step2_trace = "off", "off"
    else:
        # P2-3：step1 取值域 hit | vector_blocked | miss（hit 优先；挡下率由
        # analyze_hitl_shadow.py 按值计数——只读兼容加值，审计键集不变）
        if step1_any_hit:
            step1_trace = "hit"
        elif step1_any_vector_blocked:
            step1_trace = "vector_blocked"
        else:
            step1_trace = "miss"
        if "upgraded" in step2_outcomes:
            step2_trace = "upgraded"
        elif "dropped" in step2_outcomes:
            step2_trace = "dropped"
        elif "stayed" in step2_outcomes:
            step2_trace = "stayed"
        elif "failed" in step2_outcomes:
            step2_trace = "failed"
        else:
            step2_trace = "skipped"
    # 轮级分数=未清空子问题 top1_rerank 最大值（全空省略、非有限不入——键可省口径；
    # 保守聚合下 score 仅供标定参考，轮级行为由 round_after 决定）
    score_vals = [
        float(r.top1_rerank)
        for r, z in zip(results, base_zones)
        if z != _ZONE_EMPTY
        and r.top1_rerank is not None
        and math.isfinite(float(r.top1_rerank))
    ]
    block: dict[str, Any] = {
        "enabled": True,
        "pure_kb_min": zones_cfg.pure_kb_min,
        "gray_min": zones_cfg.gray_min,
        # v1.65 双轴：向量门消费值快照（键可省口径的姊妹键恒在——判定时消费值）
        "vector_pure_min": zones_cfg.vector_pure_min,
        "zone": round_after,
        "zone_before": round_before,
        "ladder": {"step1": step1_trace, "step2": step2_trace},
        # P2-8：阶梯耗时单列（gate_ms 维持阶梯前结算；R57 的 ≤3s 验证面挂本键）
        "ladder_ms": int((perf_counter() - started) * 1000),
    }
    if score_vals:
        block["score"] = max(score_vals)
    return _ZonesJudgement(
        results=enriched_results,
        final_zones=final_zones,
        zone_srcs=zone_srcs,
        round_before=round_before,
        round_after=round_after,
        block=block,
    )


@dataclass(frozen=True)
class _PendingLiteralVet:
    """并行字面验证腿的待取结果（并发共享 task 修复轮）。

    `_run_literal_vet` 以共享任务与检索扇出同窗并发；每个子问题在检索重活完成后
    从**同一任务**取自己的 outcome（await 共享 Task 幂等）——等待重叠在检索耗时
    内，门段 wall 不再无条件叠加字面步（其自带 ≤1s 超时包络不变）。
    """

    task: "asyncio.Task[list[LiteralVetOutcome | None]]"
    index: int

    async def resolve(self) -> LiteralVetOutcome | None:
        outcomes = await self.task
        if not isinstance(outcomes, list) or self.index >= len(outcomes):
            return None  # 形状防御（_run_literal_vet 恒返回等长 list）
        return outcomes[self.index]


async def _resolve_literal_vet(
    value: LiteralVetOutcome | _PendingLiteralVet | None,
) -> LiteralVetOutcome | None:
    """`literal_vet` 入参归一（既有调用面传结果；门并发面传待取句柄）。"""
    if isinstance(value, _PendingLiteralVet):
        return await value.resolve()
    return value


def _settle_pending_literal_task(task: "asyncio.Task[list[LiteralVetOutcome | None]]") -> None:
    """扇出异常/取消时收口共享字面验证任务（防悬挂任务/未取异常告警）。

    成功路径各子问题已 await 同一任务（done）；此处仅兜底：未完成→cancel，
    已完成→消费异常（异常语义已由检索侧 gather/上层异常收口面处理，不在此吞改）。
    """
    if not task.done():
        task.cancel()
    elif not task.cancelled():
        task.exception()


async def _run_literal_vet(
    section: Mapping[str, Any] | None,
    queries: Sequence[str],
    *,
    retriever: KbRetriever,
    user_id: Any,
) -> list[LiteralVetOutcome | None]:
    """逐子问题专名探测 + 一轮合并字面验证（REQ-071 A 段，判定零 LLM）。

    - `enabled=false`/子节缺失 → 逐子问题 None（零探测零查询——G3 键省略）；
    - 探测零 term → unknown/term_count=0（**不进 SQL、永不判空**）；
    - 一轮合并一次查询（`literal_exists_batch`；重活/超时/取消语义归方法自身 1s
      包络，本函数再兜一层同一常量超时——注入假体亦受包络）；失败/超时/返回形状
      不符 → 全部 unknown（R38 同向：「不知道」≠「没有」）；**取消信号穿透**；
    - 结果严格布尔读取（True→present / False→absent / 非布尔→unknown）。
    """
    enabled, stoplist = _literal_vet_params(section)
    if not enabled:
        return [None] * len(queries)
    terms_per_query = [extract_proper_terms(query, stoplist=stoplist) for query in queries]
    if not any(terms_per_query):
        return [
            literal_vet_outcome(term_count=0, present=None) for _ in queries
        ]
    try:
        async with asyncio.timeout(LITERAL_VET_TIMEOUT_S):
            flags = await retriever.literal_exists_batch(
                terms_per_query, user_id=user_id
            )
    except TurnCanceledSignal:
        raise  # 取消非故障——不吞进 unknown（节点边界透传）
    except Exception as exc:  # noqa: BLE001 —— 通道失败/超时=unknown 不判空（R38）
        AgentLog(
            message=(
                "kb_literal_vet 字面验证失败回落 unknown（不判空）："
                f"{type(exc).__name__}"
            ),
            graph="kb_gate",
            node="kb_literal_vet",
        ).warning()
        return [
            literal_vet_outcome(term_count=len(terms), present=None)
            for terms in terms_per_query
        ]
    if not isinstance(flags, (list, tuple)) or len(flags) != len(queries):
        # 返回形状不符（防御形态）：不猜测、不判空
        AgentLog(
            message="kb_literal_vet 验证结果形状不符回落 unknown（不判空）",
            graph="kb_gate",
            node="kb_literal_vet",
        ).warning()
        return [
            literal_vet_outcome(term_count=len(terms), present=None)
            for terms in terms_per_query
        ]
    return [
        literal_vet_outcome(
            term_count=len(terms),
            present=flag if isinstance(flag, bool) else None,
        )
        for terms, flag in zip(terms_per_query, flags)
    ]


def _weights_or_default(type_weights: Sequence[float] | None) -> tuple[float, float]:
    """题型分轴安全读取（[bm25_w, vec_w] 恰两非负数字；畸形回落兜底档）。"""
    if not isinstance(type_weights, (list, tuple)) or len(type_weights) != 2:
        return _DEFAULT_WEIGHTS
    bm25_w, vec_w = type_weights
    for weight in (bm25_w, vec_w):
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or weight < 0:
            return _DEFAULT_WEIGHTS
    return (float(bm25_w), float(vec_w))


async def retrieve_top_k_single_query(
    retriever: KbRetriever,
    query: str,
    *,
    user_id: Any,
    query_index: int,
    es_on: bool,
    vec_on: bool,
    per_query_top_k: int = 30,
    rrf_k: int = 60,
    kb_fuse_top_k: int = 20,
    type_weights: Sequence[float] | None = None,
    dual_channel_timeout_s: float = 3.0,
    rerank_alias: str,
    rerank_timeout_s: float = 2.0,
    preview_rerank_cap: int = 3,
    noise_floor: Mapping[str, Any] | None = None,
    guards: ContentGuardConfig | None = None,
    literal_vet: LiteralVetOutcome | _PendingLiteralVet | None = None,
    rerank_input: str = "title",
    rerank_content_max_chars: int = 400,
    merge_group_keep: int = 1,
    merge_image_exempt: bool = False,
    sibling_attach_max: int = 0,
    literal_boost_enabled: bool = False,
    literal_boost_action: str = "demote",
    literal_boost_stoplist: Sequence[str] = (),
) -> GateQueryResult:
    """单 query「检索到 Top K」可复用管线（门节点消费；kb_search 共享形态）。

    流程（ARCH §4.1 :485 组装路径）：双通道 gather 真并发（各腿自持包络）→
    `_candidate_from_row`（channel_rank 保留——RRF 分轴输入）→ filter_candidates
    （B15 顺序锁，drop 不计命中）→ rrf_fuse_kb → 【A3】RRF 空=判空零 rerank →
    非空时仅 preview 子集 rerank（OQ-10）→ 多信号地板判定（视同空则清空条目）→
    专名字面验证（`literal_vet.state=="absent"` 同样清空——与地板 OR 关系）。

    **REQ-074 检索质量键组（§3 v1.68，全部键控缺省=现状逐字节 G3）**：
    - `rerank_input`/`rerank_content_max_chars`（W1）：门内 preview rerank documents
      形态——title 态（缺省）=「title or url」逐字节；title_content 态=「标题链+
      正文前 N 字符」（与供给链 fuse_rerank 同批切换——调研 §5.3② 防两套口径）；
    - `merge_group_keep`/`merge_image_exempt`/`sibling_attach_max`（W2）：融合段
      rrf_fuse_kb 组内保留/豁免/挂接（报告 §8.3 门内 preview 同步注——门与供给
      同源 rrf_fuse_kb 自动同形）；
    - `literal_boost_*`（W3）：专名必现降权/剔除——**安全侧硬约束**：子查询零
      term / term 未检查（literal_vet 未启用=None）/ `literal_vet.state != present`
      → 机制不生效（构造 LiteralBoostParams 才传入 rrf_fuse_kb）；启用时字面验证
      在融合段之前提前取结果（await 共享任务幂等——并发共享 task 修复轮），
      缺省路径取结果时点不变（逐字节）。

    失败语义：全部启用通道失败 → `status="channel_failed"`（不判无）；rerank 失败
    → 异常上抛（R38——调用方回落现状 hybrid）；单通道失败 → 成功通道结果照常
    （部分成功≠未知）。`literal_vet=None`（未启用）=零行为面（G3 现状逐字节）；
    传 `_PendingLiteralVet`（门并发面）时仅在判定出口 await 共享任务（并发共享
    task 修复轮）。
    """
    weights = _weights_or_default(type_weights)

    async def _run_bm25() -> list[dict[str, Any]]:
        async with asyncio.timeout(dual_channel_timeout_s):
            return await retriever.bm25_search(query, user_id=user_id, k=per_query_top_k)

    async def _run_vector() -> list[dict[str, Any]]:
        async with asyncio.timeout(dual_channel_timeout_s):
            return await retriever.vector_search(query, user_id=user_id, k=per_query_top_k)

    legs: list[tuple[str, Any]] = []
    if es_on:
        legs.append(("bm25", _run_bm25()))
    if vec_on:
        legs.append(("vector", _run_vector()))
    outcomes = await asyncio.gather(*(leg for _, leg in legs), return_exceptions=True)

    bm_rows: list[dict[str, Any]] = []
    vec_rows: list[dict[str, Any]] = []
    failed_legs = 0
    for (channel, _), outcome in zip(legs, outcomes):
        if isinstance(outcome, BaseException):
            failed_legs += 1
        elif channel == "bm25":
            bm_rows = outcome
        else:
            vec_rows = outcome
    if legs and failed_legs == len(legs):
        # 全部启用通道失败=「不知道」（plan §4.0 原则 3）——调用方回落现状 hybrid
        return GateQueryResult(status="channel_failed")

    candidates = [
        _candidate_from_row(row, query_index=query_index, rank=rank)
        for rows in (bm_rows, vec_rows)
        for rank, row in enumerate(rows, start=1)
    ]
    kept, filter_errors = filter_candidates(candidates, guards, stage="search")

    # 向量腿 top1 余弦相似度（retrieval.py vector_search score=1-余弦距离=相似度
    # 本身；取自原始通道行、先于 RRF——地板向量腿输入）。非有限值（NaN/INF）按
    # 「键可省不伪造」口径丢弃（安全审计 P3：NaN 落 jsonb 会静默丢审计行）
    top1_vector_sim: float | None = None
    if vec_rows:
        finite_scores = [
            score
            for score in (float(row.get("score") or 0.0) for row in vec_rows)
            if math.isfinite(score)
        ]
        if finite_scores:
            top1_vector_sim = max(finite_scores)

    # REQ-074 W3（§3 v1.68）：专名必现融合段——安全侧前置（零 term / term 未检查 /
    # state != present → None=不生效）；启用时字面验证提前取结果（await 共享任务
    # 幂等——并发共享 task），缺省路径取结果时点不变
    literal_boost_filter: LiteralBoostParams | None = None
    literal_boost_outcome: LiteralVetOutcome | None = None
    if literal_boost_enabled:
        literal_boost_outcome = await _resolve_literal_vet(literal_vet)
        boost_terms = extract_proper_terms(query, stoplist=literal_boost_stoplist)
        if (
            literal_boost_outcome is not None
            and literal_boost_outcome.state == "present"
            and boost_terms
        ):
            literal_boost_filter = LiteralBoostParams(
                action=literal_boost_action if literal_boost_action in ("demote", "drop") else "demote",
                terms=boost_terms,
            )

    fused = rrf_fuse_kb(
        kept,
        rrf_k=rrf_k,
        kb_fuse_top_k=kb_fuse_top_k,
        weights=weights,
        merge_params=MergeQualityParams(
            merge_group_keep=merge_group_keep,
            merge_image_exempt=merge_image_exempt,
            sibling_attach_max=sibling_attach_max,
        ),
        literal_boost=literal_boost_filter,
    )

    if not fused:
        # A3 硬约束：RRF 空=判空、跳过 rerank（空 documents 裸调=网关 400）
        literal_state, literal_terms = _literal_observations(
            literal_boost_outcome
            if literal_boost_enabled
            else await _resolve_literal_vet(literal_vet)
        )
        return GateQueryResult(
            status="ok",
            entries=[],
            top_k_count=0,
            top1_vector_sim=top1_vector_sim,
            filter_errors=filter_errors,
            literal_vet=literal_state,
            literal_term_count=literal_terms,
        )

    floor_enabled, vector_sim_min, rerank_top1_min = _floor_params(noise_floor)

    # OQ-10：只 rerank 预览所需少量条目（cap=preview_count，validator 值域 1~5）
    cap = max(1, int(preview_rerank_cap))
    subset = fused[:cap]
    # REQ-074 W1：documents 形态键控（§3 v1.68）——title 态（缺省）=「title or url」
    # 逐字节；title_content 态 KB 卡=「标题链+正文前 N 字符」（与供给链同批切换）
    documents = [
        rerank_document_for(item, mode=rerank_input, max_chars=rerank_content_max_chars)
        for item in subset
    ]
    scores = await rerank_via_gateway(
        query, documents, model_alias=rerank_alias, timeout_s=rerank_timeout_s
    )

    # 非有限 rerank 分（NaN/INF）不参与 top1 聚合（键可省口径；NaN 落 jsonb 会
    # 静默丢审计行——安全审计 P3）；预览排序剔除非有限分（同源口径）
    non_null = [
        score
        for score in (float(s) for s in scores if s is not None)
        if math.isfinite(score)
    ]
    top1_rerank: float | None = max(non_null) if non_null else None
    scored_preview = [
        dict(item, rerank_score=float(s))
        for item, s in zip(subset, scores)
        if s is not None and math.isfinite(float(s))
    ]
    # rerank 分降序（None 分已剥除——预览序只用有分条目；同分稳定保 RRF 原序）
    scored_preview.sort(key=lambda item: item["rerank_score"], reverse=True)

    floored = evaluate_noise_floor(
        floor_enabled=floor_enabled,
        vector_sim_min=vector_sim_min,
        rerank_top1_min=rerank_top1_min,
        vector_channel_enabled=vec_on,
        vector_top1_sim=top1_vector_sim,
        rerank_top1=top1_rerank,
    )
    # 专名字面验证腿（REQ-071 A 段）：absent → 该子问题视同空（与地板 OR 关系）；
    # 与 floor 同一出口（entries/preview 清空、top_k_count=0），verdict 聚合照常。
    # 并发共享 task：并发面在此取共享任务结果（检索重活已先完成，等待重叠在扇出内）；
    # REQ-074 W3：literal_boost 启用时结果已提前取（同一共享任务 await 幂等）——复用。
    literal_outcome = (
        literal_boost_outcome
        if literal_boost_enabled
        else await _resolve_literal_vet(literal_vet)
    )
    literal_absent = literal_outcome is not None and literal_outcome.state == "absent"
    empty = floored or literal_absent
    literal_state, literal_terms = _literal_observations(literal_outcome)

    entries = [] if empty else fused
    return GateQueryResult(
        status="ok",
        entries=entries,
        preview_entries=[] if empty else scored_preview,
        floored=floored,
        top_k_count=len(entries),
        top1_vector_sim=top1_vector_sim,
        top1_rerank=top1_rerank,
        filter_errors=filter_errors,
        literal_vet=literal_state,
        literal_term_count=literal_terms,
    )


# ---- 门节点（B22 批次 2 第三段：接 fast 子图，plan §3.2 / ARCH §4.1 :484）----


def _int_or(value: Any, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return default
    return value


def _hitl_section(spec: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """spec.hitl 安全读取（缺节/非 Mapping → 空表——enabled 读法恒 False=G3 缺省）。"""
    hitl = (spec or {}).get("hitl") if isinstance(spec, Mapping) else None
    return hitl if isinstance(hitl, Mapping) else {}


def hitl_gate_armed(state: Mapping[str, Any], spec: Mapping[str, Any] | None) -> bool:
    """门前置判定（plan §4.1 第一级跳过判定——**零 IO**，search_fanout 条件边消费）。

    armed = `hitl.enabled=true` ∧ 首趟〔correction_round=0，纠错第二趟不进门——
    kb_route.py:99-100 同源〕∧ `query_type ∉ hitl.skip_query_types`〔缺省
    navigational/temporal 不进门——「不进门」≠web 直达，走现状 hybrid，hitl-OQ-15〕
    ∧ `kb_available=true`〔双通道全关=「不可用」与「零命中」两件事——前者走既有
    降级不进门〕。G3：hitl 关闭（缺省）恒 False=现状路径逐字节。
    """
    hitl = _hitl_section(spec)
    if hitl.get("enabled") is not True:
        return False
    if int(state.get("correction_round") or 0) != 0:
        return False
    skip = hitl.get("skip_query_types")
    skip_types = tuple(skip) if isinstance(skip, (list, tuple)) else _DEFAULT_SKIP_QUERY_TYPES
    if str(state.get("query_type") or "other") in skip_types:
        return False
    return kb_available(spec)


def _web_sends(state: Mapping[str, Any], queries: Sequence[str]) -> list[Send]:
    """web_search Send×N（入参投影与 search_fanout web Send 逐键同构——B15 spec
    随 Send 输入投影进节点）。"""
    spec = state.get("spec")
    total = len(queries)
    return [
        Send(
            "web_search",
            {
                "query": str(query),
                "query_lang": state.get("query_lang") or "en",
                "time_range": state.get("time_range"),
                "search_query_index": index,
                "search_query_total": total,
                "spec": spec,
            },
        )
        for index, query in enumerate(queries)
    ]


def _kb_sends(state: Mapping[str, Any], queries: Sequence[str]) -> list[Send]:
    """kb_search Send×N（入参投影与 search_fanout kb Send 逐键同构）。"""
    spec = state.get("spec")
    total = len(queries)
    return [
        Send(
            "kb_search",
            {
                "query": str(query),
                "search_query_index": index,
                "search_query_total": total,
                "user_id": state.get("user_id"),
                "spec": spec,
            },
        )
        for index, query in enumerate(queries)
    ]


def route_by_approval(state: Mapping[str, Any]) -> str | list[Send]:
    """START 条件入口两阶段恢复路由（plan §3.4 / ARCH §4.1 :484 条件入口）。

    - 无 `approval_choice`（阶段 1 常规入图）→ `rewrite`（G3：现状 START→rewrite
      边的条件化改写，行为逐字节）；
    - 阶段 2（approval_choice 在场——rewritten_queries 等门载荷已随初始 state 由
      TurnRunner 注入，**不重改写**零 stage(rewrite)）：
      - `kb_only` → 直达 `merge_dedupe`（**零 kb Send**——KB 候选已随 stage-2 初始
        state 注入 `candidates`，约束④；stage(search,running,label=检索知识库) 由
        阶段 2 恢复入口发布，api.md §7.2:845——TurnRunner 段接线）；
      - `web_only` → web Send×N（KB 候选丢弃）；
      - `both`/`custom`〔custom 缺省范围=两者〕→ 现状 web+kb 双 Send（与常规形态
        同构，api.md §7.4:1077-1078——零 kb Send 仅 kb_only 形态）。
    """
    choice = state.get("approval_choice")
    if not choice:
        return "rewrite"
    queries = [str(q) for q in (state.get("rewritten_queries") or [])]
    if not queries:
        return "merge_dedupe"
    if choice == "kb_only":
        return "merge_dedupe"
    if choice == "web_only":
        return _web_sends(state, queries)
    return _web_sends(state, queries) + _kb_sends(state, queries)


def route_after_gate(state: Mapping[str, Any]) -> str | list[Send]:
    """kb_gate 出条件边**四叉**（plan §3.2；REQ-073/A59 v1.60 增 pure_kb）：

    - `await`（enforce 有命中）→ `approval_wait`（空操作终结——图自然 END，TurnRunner
      落 awaiting + 载荷后协程返回）；
    - `pure_kb`（enforce 三段置信带 pure 带，REQ-073/A59）→ 直达 `merge_dedupe`
      （零 web/kb Send——KB 候选已由门节点写入 candidates，复用 kb_only 下游消费面，
      不落 awaiting、不开阶段 2、零弹窗）；
    - `web_only`（enforce 全空）→ web Send×N（图一次跑完不中断；KB 候选不进
      candidates——门节点已丢弃）；
    - `hybrid`（shadow 观测 / 通道失败回落 / 门内异常回落 / 前置竞态防御）→ 现状
      web+kb 双 Send（web 段在前供给序，search_fanout hybrid 同形态——shadow 轮由此
      保持现状事件逐字节）。
    """
    action = state.get("kb_gate_action")
    if action == "await":
        return "approval_wait"
    if action == "pure_kb":
        return "merge_dedupe"
    queries = [str(q) for q in (state.get("rewritten_queries") or [])]
    if not queries:
        return "merge_dedupe"  # 防御：无子问题直达汇聚（前置已在扇出边判定）
    if action == "web_only":
        return _web_sends(state, queries)
    return _web_sends(state, queries) + _kb_sends(state, queries)


def approval_wait(state: Any, config: RunnableConfig | None = None) -> dict[str, Any]:
    """空操作终结节点（plan §3.2）：只为让图自然 END——TurnRunner 消费终态流、
    落 awaiting_approval + turn_approvals 载荷后协程返回（两阶段执行，ADR-019）。

    同步零操作（零 IO 零 state 更新）——langgraph 节点 sync/async 混用合法。"""
    return {}


def _materialize_previews(
    results: Sequence[GateQueryResult], *, preview_count: int, preview_chars: int
) -> list[dict[str, Any]]:
    """预览物化（api.md §7.2 previews 形态；OQ-02：3 条/200 字）。

    跨子问题按 chunk_id 去重、按门内 rerank 分全局降序（rerank 分跨 query 可比——
    plan §4.1 预览排序口径）、excerpt 服务端截断 ≤preview_chars（前端零二次处理）。
    输出键集恰为契约六键；分数不下发（rerank_score 不进 preview 条目）。
    """
    pool: list[dict[str, Any]] = []
    seen: set[str] = set()
    for result in results:
        for entry in result.preview_entries:
            chunk_id = str(entry.get("chunk_id"))
            if chunk_id in seen:
                continue
            seen.add(chunk_id)
            pool.append(entry)
    pool.sort(key=lambda e: float(e.get("rerank_score") or 0.0), reverse=True)
    previews: list[dict[str, Any]] = []
    for entry in pool[: max(1, preview_count)]:
        content = str(entry.get("content") or "")
        previews.append(
            {
                "kb_doc_id": entry.get("kb_doc_id"),
                "chunk_id": entry.get("chunk_id"),
                "title": entry.get("title"),
                "heading_path": list(entry.get("heading_path") or []),
                "excerpt": content[: max(1, preview_chars)],
                "query_index": entry.get("search_query_index"),
            }
        )
    return previews


def _dedupe_candidates(results: Sequence[GateQueryResult]) -> list[dict[str, Any]]:
    """阶段 2 复用候选：各子问题 RRF 融合条目并集按 chunk_id 去重（同 chunk 跨子
    问题留最高融合分——约束④「门内 TopK 并集按 chunk_id 去重注入 candidates」），
    融合分降序（KB-only 注入后 merge_dedupe 按供给序消费）。

    **P3-8（修复轮）持久化载荷净化**：装配出口剥离内部诊断键 `literal_boost`
    （merge_dedupe demote 留痕；grep 实证载荷下游零消费方——本函数是 payload
    `kb_candidates` 与 pure 轮 `state.candidates` 的单一装配出口）。剥离只在出口
    浅拷贝时进行：门内 preview/step1 判定链与 boost 过滤仍消费原条目，零影响。
    """
    best: dict[str, dict[str, Any]] = {}
    for result in results:
        for entry in result.entries:
            chunk_id = str(entry.get("chunk_id"))
            current = best.get(chunk_id)
            if current is None or float(entry.get("score") or 0.0) > float(
                current.get("score") or 0.0
            ):
                clean = dict(entry)
                clean.pop("literal_boost", None)
                best[chunk_id] = clean
    return sorted(best.values(), key=lambda e: float(e.get("score") or 0.0), reverse=True)


def _weights_for(
    kb_section: Mapping[str, Any], query_type: str
) -> tuple[float, float]:
    """题型分轴读取（kb.type_weights[query_type]=[bm25_w, vec_w]；缺键/畸形回落
    兜底档——kb_search type_weights 读取同源形态）。"""
    mapping = kb_section.get("type_weights")
    pair = mapping.get(query_type) if isinstance(mapping, Mapping) else None
    if not isinstance(pair, (list, tuple)) or len(pair) != 2:
        return _DEFAULT_WEIGHTS
    bm25_w, vec_w = pair
    for weight in (bm25_w, vec_w):
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or weight < 0:
            return _DEFAULT_WEIGHTS
    return (float(bm25_w), float(vec_w))


def _gate_error(code: str, detail: dict[str, Any]) -> dict[str, Any]:
    return {"code": code, "detail": detail}


#: 落痕题型白名单=state.QueryType 八值（与 TurnRunner turns.query_type 落库面同源
#: 判定；本模块不 import services——依赖方向 agent → 无上层，白名单各自从
#: state.QueryType 取 args，双面同源常量）
_QUERY_TYPE_VALUES: frozenset[str] = frozenset(get_args(QueryType))


def _audit_query_type(value: Any) -> str | None:
    """审计快照题型：契约八值原样，其它值/非 str 一律 None（与 turns 侧
    `_query_type_or_none` 同口径——不写 "other" 兜底，避免污染标定分组）。"""
    return value if isinstance(value, str) and value in _QUERY_TYPE_VALUES else None


def _audit_payload(
    *,
    mode: str,
    gate: str,
    verdict: str,
    subqueries: list[dict[str, Any]],
    gate_ms: int,
    query_type: str | None,
    noise_floor: Mapping[str, Any] | None,
    literal_vet: Mapping[str, Any] | None = None,
    zones: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """审计形态 gate_payload（data-model §1.20 v1.24 / v1.32；shadow / no_hit 行专用）。

    **为 SSE `extra.hitl` 判定帧的超集**（判定帧四键 gate/verdict/subqueries/
    gate_ms 之外增 schema_version/form/mode/noise_floor），落库自含（标定脚本不
    依赖 SSE 帧/turn_events）：`{schema_version, form, mode, gate, verdict,
    subqueries, gate_ms, query_type, noise_floor[, literal_vet][, zones]}`——`form="audit"` 恒在，
    与阶段 2 恢复形态按键集互斥（恢复形态无 form 键、本形态无
    kb_candidates/rewritten_queries/planner）。`noise_floor` 为判定时刻实际消费的
    sanitized 三键快照（`_floor_params` 输出值，非 Nacos 原文——畸形值已回落
    0.0/false）；`literal_vet` **仅启用时携带** `{enabled: true}`（v1.32 键可省
    口径——enabled=false/子节缺失时整个键省略，不置 null）；`zones` **仅
    `zones.enabled=true` 时携带**（v1.39 键可省口径——整键省略=存量审计行逐字节
    G3），其内为判定时刻快照 `{enabled, pure_kb_min, gray_min, zone, zone_before,
    ladder: {step1, step2}, ladder_ms[, score]}`（`ladder_ms`=升级阶梯耗时单列，
    R57 ≤3s 验证面；`gate_ms` 维持阶梯前结算）。`subqueries` 浅拷贝
    （与 hits_summary 等值但非同一对象——防未来就地修改双向漂移）。纯落痕：
    verdict/action/事件面零触碰（G3）。
    """
    floor_enabled, vector_sim_min, rerank_top1_min = _floor_params(noise_floor)
    payload: dict[str, Any] = {
        "schema_version": GATE_PAYLOAD_SCHEMA_VERSION,
        "form": "audit",
        "mode": mode,
        "gate": gate,
        "verdict": verdict,
        "subqueries": list(subqueries),
        "gate_ms": gate_ms,
        "query_type": query_type,
        "noise_floor": {
            "enabled": floor_enabled,
            "vector_sim_min": vector_sim_min,
            "rerank_top1_min": rerank_top1_min,
        },
    }
    literal_enabled, _ = _literal_vet_params(literal_vet)
    if literal_enabled:
        # 键可省口径（data-model §1.20 v1.32）：未启用时整个键省略
        payload["literal_vet"] = {"enabled": True}
    # v1.39（REQ-073）：zones 键仅在 enabled=true 时携带（整键省略=存量审计行逐字节
    # 不变 G3）；快照为判定时刻运行时消费值（非 Nacos 原文——畸形已回落）
    if isinstance(zones, Mapping) and zones.get("enabled") is True:
        payload["zones"] = dict(zones)
    return payload


async def kb_gate(state: Any, config: RunnableConfig | None = None) -> dict[str, Any]:
    """KB 语料条件化审批门节点（api.md §7.4 带审批形态/web 直达形态的图内承载）。

    判定树（plan §4.1 / api.md §7.4:1086-1094）——判定零 LLM（ADR-019 决策②）：
    1. **前置竞态防御**：hitl 关闭（扇出边 armed 后 spec 快照漂移的纵深兜底）→
       现状 hybrid 直通零检索；
    2. **语料探针**（kb_search 修订注 6 同谓词——语料空=web 直达；探针超时按非空
       继续检索）：逐子问题 `retrieve_top_k_single_query` 并发（信号量帽
       GATE_CONCURRENCY_LIMIT=4，对齐 kb_search Send×N 量级——约束⑤）；
    3. **任一子问题全部通道失败** → 回落现状 hybrid + errors[] `hitl_gate_error`
       （「检索失败不是零命中」不判无；契约 detail={"stage":"kb_gate"}）；
    4. **门内代码异常**（含 rerank 失败——异常上抛在此捕获）→ 同 3（R38：异常与
       空结果类型上分开）；
    5. **地板后全空** → web 直达（action=web_only）：图一次跑完不中断、KB 候选不进
       candidates、payload=None（no_hit 轻量无载荷）、errors[] `hitl_no_hit`；
    6. **任一有值** → has_hit：enforce=await（弹窗，approval_wait END）；shadow=
       现状 hybrid（行为一律现状、零弹窗零直达）。
    7. **三段置信带（REQ-073/A59 修复轮口径）**：`hitl.zones.enabled=true` 时按
       **轮级保守聚合**四出——全部子问题 pure→pure_kb 直答 / 全空→web_only /
       其余→await（弹窗）。**阶梯只在灰带跑**（`[gray_min, pure_kb_min)`；low 带
       `[noise_floor, gray_min)` 直接弹窗不进阶梯）；shadow 期分区与阶梯真跑、
       只记反事实（verdict/all_empty/previews/payload 一律按首轮结果）。

    留痕面：`stage(rewrite, done).extra.hitl` 判定帧（gate=triggered|shadow +
    verdict + subqueries + gate_ms——第二帧 done 同 key 多次出现合法 §7.2，SSE/
    turn_events 面携带判定留痕；turns.timing 无 running 开档自然不配对，2.5
    stages[].extra 自 turn_events 重建）；errors[] 诊断条随 errors 通道（均不置
    degraded）；AgentLog WARN 同步（异常面）。**v1.24 落痕增量**：state
    `kb_gate_audit`（审计形态 dict——shadow/no_hit 审计行 gate_payload 持久化源，
    **为 `extra.hitl` 判定帧的超集**〔+schema_version/form/mode/noise_floor〕）与
    `hits_summary[].top1_vector_sim?`——纯观测、不参与判定（G3）。
    """
    ensure_not_canceled(config)  # 门在阶段 1 内有协程——节点边界取消感知（plan §9）
    spec = state.get("spec")
    spec = spec if isinstance(spec, Mapping) else {}
    hitl = _hitl_section(spec)
    if hitl.get("enabled") is not True:
        # 前置竞态防御（armed 已在扇出边判定；零检索直通=纵深兜底）
        return {"kb_gate_action": "hybrid"}

    queries = [str(q) for q in (state.get("rewritten_queries") or [])]
    if not queries:
        return {"kb_gate_action": "hybrid"}

    configurable = (config or {}).get("configurable") or {}
    retriever: KbRetriever | None = configurable.get("kb_retriever")
    kb_section = spec.get("kb") if isinstance(spec.get("kb"), Mapping) else {}
    kb_section = kb_section if isinstance(kb_section, Mapping) else {}
    es_on, vec_on = kb_channels_enabled(spec)
    shadow = hitl.get("shadow") is True
    preview_count = _int_or(hitl.get("preview_count"), 3)
    preview_chars = _int_or(hitl.get("preview_chars"), 200)
    query_type = str(state.get("query_type") or "other")
    weights = _weights_for(kb_section, query_type)
    zones_cfg = _zones_params(
        hitl.get("zones"), noise_floor=hitl.get("noise_floor")
    )  # REQ-073：enabled=false=现状二值逐字节；OQ-11 运行面第二道防线随读
    # 门内检索参数（首轮与 step2 加宽共源——语义不变，仅 step2 覆盖 per_query_top_k/
    # preview_rerank_cap，zone-OQ-04 必须同步放宽 rerank 截取否则扩档白做）
    base_top_k = _int_or(kb_section.get("per_query_top_k"), 30)
    base_rrf_k = _int_or(kb_section.get("rrf_k"), 60)
    base_fuse_top_k = _int_or(kb_section.get("kb_fuse_top_k"), 20)
    dual_timeout = float(kb_section.get("dual_channel_timeout_s") or 3)
    rerank_alias = str(
        (configurable.get("model_mapping") or MODEL_MAPPING_CONFIG).get("rerank")
        or MODEL_MAPPING_CONFIG["rerank"]
    )
    rerank_timeout = float(kb_section.get("rerank_timeout_s") or 2)
    guard_cfg = load_content_guard_config(spec)
    # REQ-074 检索质量键组（§3 v1.68——全部键控缺省=现状逐字节 G3）：W1 rerank 输入
    # 形态两键 + W2 归并段三键 + W3 专名必现两键；stoplist 与 hitl.literal_vet 同源
    # （P2-9 同一读取面——boost term 提取与字面验证同词汇表，防两套口径）
    rerank_mode, rerank_max_chars = rerank_input_params(kb_section)
    merge_keys = merge_quality_params(kb_section)
    boost_enabled, boost_action = _literal_boost_params(kb_section)
    _, boost_stoplist = _literal_vet_params(hitl.get("literal_vet"))
    if retriever is None:
        # 装配缺失（灰度安全同 kb_search kb_retriever_unwired 判读）→ 回落现状 hybrid
        AgentLog(
            message="kb_gate kb_retriever 未注入——回落现状 hybrid",
            graph="fast",
            node="kb_gate",
        ).warning()
        return {
            "kb_gate_action": "hybrid",
            "errors": [_gate_error("hitl_gate_error", {"stage": "kb_gate"})],
        }

    started = perf_counter()
    literal_task: asyncio.Task[list[LiteralVetOutcome | None]] | None = None
    try:
        semaphore = asyncio.Semaphore(GATE_CONCURRENCY_LIMIT)
        # 专名字面验证（REQ-071 A 段）：一轮合并一次 pg 查询（启用时）；失败/超时
        # =unknown 不判空。**并发共享 task：与检索扇出同窗并发**（共享任务——各子问题在
        # 检索重活后按 index 取结果；门段 wall 不再无条件叠加字面步）
        literal_task = asyncio.create_task(
            _run_literal_vet(
                hitl.get("literal_vet"),
                queries,
                retriever=retriever,
                user_id=state.get("user_id"),
            )
        )

        async def _one(index: int, query: str) -> GateQueryResult:
            async with semaphore:
                return await retrieve_top_k_single_query(
                    retriever,
                    query,
                    user_id=state.get("user_id"),
                    query_index=index,
                    es_on=es_on,
                    vec_on=vec_on,
                    per_query_top_k=base_top_k,
                    rrf_k=base_rrf_k,
                    kb_fuse_top_k=base_fuse_top_k,
                    type_weights=weights,
                    dual_channel_timeout_s=dual_timeout,
                    rerank_alias=rerank_alias,
                    rerank_timeout_s=rerank_timeout,
                    preview_rerank_cap=preview_count,
                    noise_floor=hitl.get("noise_floor"),
                    guards=guard_cfg,
                    literal_vet=_PendingLiteralVet(literal_task, index),
                    rerank_input=rerank_mode,
                    rerank_content_max_chars=rerank_max_chars,
                    merge_group_keep=merge_keys.merge_group_keep,
                    merge_image_exempt=merge_keys.merge_image_exempt,
                    sibling_attach_max=merge_keys.sibling_attach_max,
                    literal_boost_enabled=boost_enabled,
                    literal_boost_action=boost_action,
                    literal_boost_stoplist=boost_stoplist,
                )

        async def _widen_pass(index: int, query: str) -> GateQueryResult:
            """step2 加宽召回重排（REQ-073/A59 zone-OQ-04）：per_query_top_k × mult
            且 rerank 截取同步放宽到 `min(widen_rerank_cap, kb_fuse_top_k)`——
            否则多召回的条目进不了 rerank、扩档白做。其余参数与首轮同源（语义不变，
            REQ-074 检索质量键组共源——W1/W2/W3 全批同源生效面：加宽轮与首轮同一
            literal task（P2-2 修复，幂等 await）→ W3 boost 在加宽轮同样生效；
            加宽轮排序口径与首轮一致（同参 + 同 boost）。**P3-7 注**：扩档若未来补
            字面验证（而非复用共享 task），须同步 boost 口径，防两轮两套标记面）。"""
            async with semaphore:
                return await retrieve_top_k_single_query(
                    retriever,
                    query,
                    user_id=state.get("user_id"),
                    query_index=index,
                    es_on=es_on,
                    vec_on=vec_on,
                    per_query_top_k=base_top_k * zones_cfg.widen_top_k_mult,
                    rrf_k=base_rrf_k,
                    kb_fuse_top_k=base_fuse_top_k,
                    type_weights=weights,
                    dual_channel_timeout_s=dual_timeout,
                    rerank_alias=rerank_alias,
                    rerank_timeout_s=rerank_timeout,
                    preview_rerank_cap=min(zones_cfg.widen_rerank_cap, base_fuse_top_k),
                    noise_floor=hitl.get("noise_floor"),
                    guards=guard_cfg,
                    # P2-2 修复：字面 task 已由首轮扇出完成（done 才放行——防
                    # finally 收口后的 cancel 路径），同一 task+index await 幂等
                    literal_vet=(
                        _PendingLiteralVet(literal_task, index)
                        if literal_task is not None and literal_task.done()
                        else None
                    ),
                    rerank_input=rerank_mode,
                    rerank_content_max_chars=rerank_max_chars,
                    merge_group_keep=merge_keys.merge_group_keep,
                    merge_image_exempt=merge_keys.merge_image_exempt,
                    sibling_attach_max=merge_keys.sibling_attach_max,
                    literal_boost_enabled=boost_enabled,
                    literal_boost_action=boost_action,
                    literal_boost_stoplist=boost_stoplist,
                )

        results = list(await asyncio.gather(*(_one(i, q) for i, q in enumerate(queries))))
    except Exception as exc:  # noqa: BLE001 —— 门内代码异常回落现状 hybrid（R38 不判无）
        AgentLog(
            message=f"kb_gate 门内异常回落现状 hybrid：{type(exc).__name__}",
            graph="fast",
            node="kb_gate",
        ).warning()
        return {
            "kb_gate_action": "hybrid",
            "errors": [_gate_error("hitl_gate_error", {"stage": "kb_gate"})],
        }
    finally:
        # 并发共享 task：扇出异常/取消时收口共享字面验证任务（成功路径各子问题已 await）
        if literal_task is not None:
            _settle_pending_literal_task(literal_task)
    gate_ms = int((perf_counter() - started) * 1000)

    if any(result.status == "channel_failed" for result in results):
        # 任一子问题全部启用通道失败=「不知道」（plan §4.1/R28）——回落现状 hybrid
        AgentLog(
            message="kb_gate 子问题通道全败回落现状 hybrid（不判无）",
            graph="fast",
            node="kb_gate",
        ).warning()
        return {
            "kb_gate_action": "hybrid",
            "errors": [_gate_error("hitl_gate_error", {"stage": "kb_gate"})],
        }

    subqueries: list[dict[str, Any]] = []
    for index, result in enumerate(results):
        entry: dict[str, Any] = {"query_index": index, "top_k_count": result.top_k_count}
        if result.top1_rerank is not None:
            entry["top1_score"] = result.top1_rerank
        # v1.24 向量腿落痕（纯观测键不参与 verdict；无值省略键——不置 null 不伪造）
        if result.top1_vector_sim is not None:
            entry["top1_vector_sim"] = result.top1_vector_sim
        # v1.32 字面验证落痕（REQ-071；未启用时两键均省略——键可省口径）
        if result.literal_vet is not None:
            entry["literal_vet"] = result.literal_vet
            entry["term_count"] = result.literal_term_count
        subqueries.append(entry)

    def _recovery_payload(
        kb_candidates: list[dict[str, Any]],
        zones: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """阶段 2 恢复载荷（await/pure_kb 共用形态；pure_kb 无阶段 2 仅作载荷留痕）。

        **v1.39 修复轮（评审 P1-3，P1-4）**：enforce 弹窗轮增可选 `zones` 快照
        （阶段 2 按键读取、审计标定面在 approved/expired/canceled/pending 全态可读；
        `schema_version` 维持 1 不变——键可省口径，关闭 zones 时整键省略=存量形态）。
        """
        payload: dict[str, Any] = {
            "schema_version": GATE_PAYLOAD_SCHEMA_VERSION,
            "rewritten_queries": queries,
            "query_type": query_type,
            "time_range": state.get("time_range"),
            "query_lang": state.get("query_lang"),
            "kb_candidates": kb_candidates,
        }
        if isinstance(zones, Mapping) and zones.get("enabled") is True:
            payload["zones"] = dict(zones)
        return payload

    # ---- 门三段置信带判定与升级阶梯（REQ-073/A59；仅 zones.enabled——否则现状二值
    # 逐字节 G3）。shadow 期分区与阶梯**真跑**、只记反事实不改行为（§6）。----
    zones_block: dict[str, Any] | None = None
    audit_subqueries: list[dict[str, Any]] = subqueries
    enriched_results: list[GateQueryResult] = list(results)
    round_after: str | None = None
    final_zones: list[str] | None = None
    if zones_cfg.enabled:
        # 判定与阶梯收敛共享助手（fast/deep 同构——REQ-073 批次 3 复用不复制逻辑）
        _, step1_stoplist = _literal_vet_params(hitl.get("literal_vet"))
        judgement = await _evaluate_zones_ladder(
            results=results,
            queries=queries,
            zones_cfg=zones_cfg,
            widen_pass=_widen_pass,
            node_label="kb_gate",
            graph="fast",
            stoplist=step1_stoplist,  # P2-9：与 _run_literal_vet 同源停用词
        )
        enriched_results = judgement.results
        round_after = judgement.round_after
        final_zones = judgement.final_zones
        zones_block = judgement.block
        # subqueries 审计副本（带 zone?/zone_src?——仅进审计 payload，不进 SSE 帧）
        audit_subqueries = []
        for idx, sub in enumerate(subqueries):
            enriched = dict(sub)
            enriched["zone_src"] = judgement.zone_srcs[idx]
            if judgement.final_zones[idx] != _ZONE_EMPTY:
                enriched["zone"] = judgement.final_zones[idx]
            audit_subqueries.append(enriched)

    # 全空判定：enforce 取阶梯后轮级分区；**shadow 一律取首轮**（评审 P1-2：阶梯
    # 反事实不得改写 verdict/all_empty/payload/previews）
    if zones_cfg.enabled and not shadow:
        all_empty = round_after == ZONE_NO_HIT
    else:
        all_empty = all(result.top_k_count == 0 for result in results)
    verdict = "no_hit" if all_empty else "has_hit"

    errors: list[dict[str, Any]] = []
    payload: dict[str, Any] | None = None
    pure_candidates: list[dict[str, Any]] | None = None
    # 弹窗/直答消费的候选集：enforce 面按阶梯后分区过滤（降格视同空——P2-6
    # 「await 用 enriched_results」）；shadow 面沿首轮（行为现状）
    popup_results: list[GateQueryResult] = results
    if zones_cfg.enabled and not shadow and final_zones is not None:
        popup_results = [
            result
            for result, zone in zip(enriched_results, final_zones)
            if zone != _ZONE_EMPTY
        ]
    if zones_cfg.enabled and not shadow:
        # enforce 三段置信带四出（api/PRD REQ-073 用户表；轮级保守聚合）
        if round_after == ZONE_PURE:
            action = "pure_kb"
            pure_candidates = _dedupe_candidates(popup_results)
            # 描述符挂接先于写 candidates（与 await 分支同一助手——2026-12-09 缺陷不复发）
            await attach_image_descriptors(
                pure_candidates,
                retriever=retriever,
                spec=spec,
                user_id=state.get("user_id"),
                log_node="kb_gate",
            )
            payload = _recovery_payload(pure_candidates, zones=zones_block)
        elif round_after == ZONE_NO_HIT:
            action = "web_only"
            errors.append(_gate_error("hitl_no_hit", {"subqueries": subqueries}))
        else:  # gray / low（阶梯关或阶梯失败仍低带）→ 弹窗
            action = "await"
            kb_candidates = _dedupe_candidates(popup_results)
            await attach_image_descriptors(
                kb_candidates,
                retriever=retriever,
                spec=spec,
                user_id=state.get("user_id"),
                log_node="kb_gate",
            )
            payload = _recovery_payload(kb_candidates, zones=zones_block)
    elif zones_cfg.enabled and shadow:
        # shadow：行为一律现状 hybrid（分区/阶梯只落痕）；payload 形态沿 has_hit 首轮候选
        action = "hybrid"
        if not all_empty:
            payload = _recovery_payload(_dedupe_candidates(results))
    elif all_empty:
        action = "hybrid" if shadow else "web_only"
        if not shadow:
            # web 直达轮诊断留痕（enforce 专属——shadow 行为现状 KB 未被跳过）
            errors.append(_gate_error("hitl_no_hit", {"subqueries": subqueries}))
        payload = None  # no_hit 轻量无载荷（data-model §1.20 gate_payload null）
    else:
        action = "hybrid" if shadow else "await"
        kb_candidates = _dedupe_candidates(results)
        if action == "await":
            # 2026-12-09 缺陷修复（REQ-072 × B22 enforce 轮零出图）：阶段 2 kb_only
            # 不跑 kb_search（route_by_approval 直达 merge_dedupe），门载荷候选是
            # state.candidates 唯一来源——描述符必须在此挂接。shadow 无注入消费面，
            # 不白跑描述符查询（行为面零触碰）。
            await attach_image_descriptors(
                kb_candidates,
                retriever=retriever,
                spec=spec,
                user_id=state.get("user_id"),
                log_node="kb_gate",
            )
        payload = _recovery_payload(kb_candidates)

    # 判定面留痕帧（第二帧 stage(rewrite,done)——同 key 多次出现合法 §7.2）。
    # **SSE 面零新键**：subqueries 不带 zone（落痕只进审计 payload——REQ-073）。
    emit_stage(
        "rewrite",
        "done",
        extra={
            "hitl": {
                "gate": "shadow" if shadow else "triggered",
                "verdict": verdict,
                "subqueries": subqueries,
                "gate_ms": gate_ms,
            }
        },
    )

    if action == "pure_kb":
        # 纯 KB 直达 search 帧对（zone-OQ-08）：running 由门节点发、done 由 TurnRunner
        # 流收尾条件扩 pure_kb（turn_service.py）。与 kb_only 恢复形态同形，且**必须
        # 后于判定帧**（评审 P1-4/api.md §7.4 v1.60：rewrite done(hitl) → search running）。
        emit_stage("search", "running", label="检索知识库")

    update: dict[str, Any] = {
        "kb_gate_action": action,
        "kb_gate_verdict": verdict,
        "kb_gate_subqueries": subqueries,
        "kb_gate_ms": gate_ms,
        # 审计形态（shadow/no_hit/pure_kb 行 gate_payload 持久化源；zones 键仅启用时带，
        # subqueries 审计副本带 zone?/zone_src?——均只进审计、不进 SSE 帧）
        "kb_gate_audit": _audit_payload(
            mode="fast",
            gate="shadow" if shadow else "triggered",
            verdict=verdict,
            subqueries=audit_subqueries,
            gate_ms=gate_ms,
            query_type=_audit_query_type(state.get("query_type")),
            noise_floor=hitl.get("noise_floor"),
            literal_vet=hitl.get("literal_vet"),
            zones=zones_block,
        ),
    }
    if action == "pure_kb" and pure_candidates is not None:
        # pure 直答：门内同次执行写 candidates（复用 kb_only 下游消费面——zone-OQ-12）
        # + 置内部 kb_only 语义；快照级复核：summarize 节点在上游（子图前）已跑、
        # 本轮 approval_choice 于轮初重置为 ""，故此处置位不污染阶段 2 判据。
        update["candidates"] = pure_candidates
        update["approval_choice"] = "kb_only"
    if not all_empty:
        # 预览物化仅非空形态（no_hit 无预览；pure_kb 供审计行 traceability，前端不渲染）
        # popup_results：enforce 面已剔除阶梯降格子问题（P2-6 降格视同空口径统一）；
        # zones 关/shadow 面=首轮结果（G3/反事实纪律）
        update["kb_gate_previews"] = _materialize_previews(
            popup_results,
            preview_count=preview_count,
            preview_chars=preview_chars,
        )
        update["kb_gate_payload"] = payload
    else:
        update["kb_gate_previews"] = []
        update["kb_gate_payload"] = None
    if errors:
        update["errors"] = errors
    return update


# ---- deep 门（B22 批次 4 第一段：plan §3.3 / ARCH v1.83 §4.2 分期注）----
#
# 与 fast 的三点差异（机制面）：
# 1. 独立灰度键：读 `hitl.deep_enabled`（fast 的 hitl_gate_armed/kb_gate 读
#    `hitl.enabled` 零触碰——约束①互不牵动）；无 correction_round 判定（deep 无纠错回边）；
# 2. 检索单位=planner 子课题（state.subtopics）；payload 增 `planner` 键
#    {subtopics, outline}（R30 兼容扩展——schema_version=1 不变，data-model §1.20
#    :622 planner? 预留；批次 2 fast payload 无 planner 键零回归）；
# 3. 深检索由子代理工具承载、无 Send 形态——零命中/通道失败/门内异常 → route 送
#    research 同一执行继续（web/kb 消费面桩化归第二段 R36）；has_hit → approval_wait
#    空操作终结（复用批次 2 节点）。判定器/多信号地板/预览物化/候选去重全部复用
#    本模块既有纯函数（约束⑥复用不重构）。


def deep_hitl_gate_armed(state: Mapping[str, Any], spec: Mapping[str, Any] | None) -> bool:
    """deep 门前置判定（**零 IO**——deep_route_after_planner 消费）。

    armed = `hitl.deep_enabled=true`〔独立灰度键——enabled 零消费，约束①〕∧
    `query_type ∉ hitl.skip_query_types`〔缺省 navigational/temporal 不进门；
    deep planner 产 temporal 可达、navigational 恒死键〔判导航输出 factoid，
    deep_planner.py:16〕〕∧ `kb_available=true`〔双通道全关=「不可用」与「零命中」
    两件事〕。无 correction_round 判定（deep 无纠错回边）。G3：deep_enabled 缺省
    false 恒 False=现状路径逐字节。"""
    hitl = _hitl_section(spec)
    if hitl.get("deep_enabled") is not True:
        return False
    skip = hitl.get("skip_query_types")
    skip_types = tuple(skip) if isinstance(skip, (list, tuple)) else _DEFAULT_SKIP_QUERY_TYPES
    if str(state.get("query_type") or "other") in skip_types:
        return False
    return kb_available(spec)


def deep_route_after_planner(state: Mapping[str, Any]) -> str:
    """planner 出条件边（v1.46 HITL 手动重选 override 分流 + deep_enabled 门分支
    ——G3 缺省=false→research 现状逐字节，条件边与普通边执行面等价零事件差异）。

    override 在场 → 直达 research（**在 armed 判定之前分流**——门判定跳过：零门内
    检索零弹窗零 awaiting，hitl.deep_enabled/shadow 不参与判定，api.md §2.1 v1.46；
    planner 照常已跑——本函数是 planner 出边；工具面作用域归 resolve_tool_scope 读
    override 桩化，supplement 短路自动覆盖；留痕帧归 planner 节点，路由器零信号）。"""
    if override_scope_of(state) is not None:
        return "research"
    spec = state.get("spec")
    spec = spec if isinstance(spec, Mapping) else {}
    if deep_hitl_gate_armed(state, spec):
        return "kb_gate"
    return "research"


def deep_route_by_approval(state: Mapping[str, Any]) -> str:
    """START 条件入口两阶段恢复（plan §3.3）：无 `approval_choice`（阶段 1）→
    planner（现状 START→planner 边的条件化改写，行为逐字节）；阶段 2（choice 在场
    ——subtopics/outline 已随初始 state 由 TurnRunner 注入，**不重规划**零
    stage(plan)）→ research。choice 四值在 deep 面同达 research（kb_only/web_only
    的执行面差异=子代理工具作用域，桩化归第二段）。"""
    if state.get("approval_choice"):
        return "research"
    return "planner"


def deep_route_after_gate(state: Mapping[str, Any]) -> str:
    """deep kb_gate 出条件边两叉（plan §3.3）：

    - `await`（enforce 有命中）→ `approval_wait`（空操作终结——图自然 END，
      TurnRunner 落 awaiting + 载荷后协程返回）；
    - 其余（web_only 零命中继续 / hybrid shadow·通道失败·门内异常回落）→
      `research` 同一执行继续（web/kb 消费面=子代理工具，桩化归第二段 R36）。"""
    if state.get("kb_gate_action") == "await":
        return "approval_wait"
    return "research"


async def deep_kb_gate(state: Any, config: RunnableConfig | None = None) -> dict[str, Any]:
    """deep KB 审批门节点（plan §3.3 / ARCH §4.2 分期注）。

    判定树与 fast kb_gate 同构（判定零 LLM，ADR-019 决策②）——检索管线复用
    retrieve_top_k_single_query（多信号地板/R38 异常语义/部分成功语义全同源）：

    1. **前置竞态防御**：deep_enabled 关（扇出边 armed 后 spec 快照漂移的纵深兜底）
       → 现状直通零检索（action=hybrid）；
    2. **逐子课题检索**（state.subtopics，信号量帽 GATE_CONCURRENCY_LIMIT=4）；
    3. **任一子课题全部通道失败** → hybrid + errors[] hitl_gate_error（不判无）；
    4. **门内代码异常** → 同 3（R38）；
    5. **地板后全空** → action=web_only：**图不终结**——route 送 research 继续
       （零命中子代理 kb_search 桩化归第二段）；payload=None、errors[] hitl_no_hit；
    6. **任一有值** → has_hit：enforce=await（approval_wait END，TurnRunner 落
       awaiting）；shadow=hybrid（research 照跑）。
    7. **三段置信带（REQ-073/A59，批次 3 与 fast 同构）**：`hitl.zones.enabled=true`
       时轮级分区 pure→action=pure_kb（置 `approval_choice=kb_only` 直送 research；
       **deep 无 candidates 注入通道/图片消费面**——零候选写入零描述符挂接，零命中
       web 桩化由 `resolve_tool_scope` 既有机制表达）/ gray·低带→await（弹窗）/
       全空→web_only；零 LLM 升级阶梯（step1 片段级字面命中 / step2 加宽召回重排）
       由共享助手 `_evaluate_zones_ladder` 承载。缺节/`enabled=false` = 上述现状
       二值逐字节（G3）。

    留痕面：`stage(plan, done).extra.hitl` 判定帧（gate=triggered|shadow + verdict +
    subqueries + gate_ms——同 key 多次出现合法 §7.2；deep 侧 plan 帧归属随批次 4
    契约增量钉正，api.md §7.4:1723 挂账注）；AgentLog graph="deep"。**v1.24 落痕
    增量**：state `kb_gate_audit`（审计形态 dict，mode="deep"）与
    `hits_summary[].top1_vector_sim?`——纯观测、不参与判定（G3）。**v1.39 增量**
    （REQ-073）：zones 启用时审计 payload 带 `zones` 快照 + `subqueries[].zone?/
    zone_src?`（**只进审计行，不进 SSE 帧**）。
    """
    ensure_not_canceled(config)  # 门在阶段 1 内有协程——节点边界取消感知
    spec = state.get("spec")
    spec = spec if isinstance(spec, Mapping) else {}
    hitl = _hitl_section(spec)
    if hitl.get("deep_enabled") is not True:
        # 前置竞态防御（armed 已在 planner 出边判定；零检索直通=纵深兜底）
        return {"kb_gate_action": "hybrid"}

    subtopics = [str(s) for s in (state.get("subtopics") or [])]
    if not subtopics:
        return {"kb_gate_action": "hybrid"}
    outline = [dict(o) if isinstance(o, Mapping) else {"section": str(o)} for o in (state.get("outline") or [])]

    configurable = (config or {}).get("configurable") or {}
    retriever: KbRetriever | None = configurable.get("kb_retriever")
    raw_kb = spec.get("kb")
    kb_section = raw_kb if isinstance(raw_kb, Mapping) else {}
    kb_section = kb_section if isinstance(kb_section, Mapping) else {}
    es_on, vec_on = kb_channels_enabled(spec)
    shadow = hitl.get("shadow") is True
    preview_count = _int_or(hitl.get("preview_count"), 3)
    preview_chars = _int_or(hitl.get("preview_chars"), 200)
    query_type = str(state.get("query_type") or "other")
    weights = _weights_for(kb_section, query_type)
    zones_cfg = _zones_params(
        hitl.get("zones"), noise_floor=hitl.get("noise_floor")
    )  # REQ-073 批次 3：deep 同构（OQ-11 运行面第二道防线随读）
    # 门内检索参数（首轮与 step2 加宽共源——与 fast 同形：语义不变，仅 step2 覆盖
    # per_query_top_k/preview_rerank_cap，zone-OQ-04 必须同步放宽 rerank 截取）
    base_top_k = _int_or(kb_section.get("per_query_top_k"), 30)
    base_rrf_k = _int_or(kb_section.get("rrf_k"), 60)
    base_fuse_top_k = _int_or(kb_section.get("kb_fuse_top_k"), 20)
    dual_timeout = float(kb_section.get("dual_channel_timeout_s") or 3)
    rerank_alias = str(
        (configurable.get("model_mapping") or MODEL_MAPPING_CONFIG).get("rerank")
        or MODEL_MAPPING_CONFIG["rerank"]
    )
    rerank_timeout = float(kb_section.get("rerank_timeout_s") or 2)
    guard_cfg = load_content_guard_config(spec)
    # REQ-074 检索质量键组（§3 v1.68，deep 门同构共源——缺省全=现状逐字节 G3）
    rerank_mode, rerank_max_chars = rerank_input_params(kb_section)
    merge_keys = merge_quality_params(kb_section)
    boost_enabled, boost_action = _literal_boost_params(kb_section)
    _, boost_stoplist = _literal_vet_params(hitl.get("literal_vet"))
    if retriever is None:
        AgentLog(
            message="deep_kb_gate kb_retriever 未注入——回落现状路径",
            graph="deep",
            node="kb_gate",
        ).warning()
        return {
            "kb_gate_action": "hybrid",
            "errors": [_gate_error("hitl_gate_error", {"stage": "kb_gate"})],
        }

    started = perf_counter()
    literal_task: asyncio.Task[list[LiteralVetOutcome | None]] | None = None
    try:
        semaphore = asyncio.Semaphore(GATE_CONCURRENCY_LIMIT)
        # 专名字面验证（REQ-071 A 段，deep 门同构）：一轮合并一次 pg 查询。
        # 并发共享 task：与检索扇出同窗并发（共享任务——各子问题检索重活后按 index 取结果）
        literal_task = asyncio.create_task(
            _run_literal_vet(
                hitl.get("literal_vet"),
                subtopics,
                retriever=retriever,
                user_id=state.get("user_id"),
            )
        )

        async def _one(index: int, subtopic: str) -> GateQueryResult:
            async with semaphore:
                return await retrieve_top_k_single_query(
                    retriever,
                    subtopic,
                    user_id=state.get("user_id"),
                    query_index=index,
                    es_on=es_on,
                    vec_on=vec_on,
                    per_query_top_k=base_top_k,
                    rrf_k=base_rrf_k,
                    kb_fuse_top_k=base_fuse_top_k,
                    type_weights=weights,
                    dual_channel_timeout_s=dual_timeout,
                    rerank_alias=rerank_alias,
                    rerank_timeout_s=rerank_timeout,
                    preview_rerank_cap=preview_count,
                    noise_floor=hitl.get("noise_floor"),
                    guards=guard_cfg,
                    literal_vet=_PendingLiteralVet(literal_task, index),
                    rerank_input=rerank_mode,
                    rerank_content_max_chars=rerank_max_chars,
                    merge_group_keep=merge_keys.merge_group_keep,
                    merge_image_exempt=merge_keys.merge_image_exempt,
                    sibling_attach_max=merge_keys.sibling_attach_max,
                    literal_boost_enabled=boost_enabled,
                    literal_boost_action=boost_action,
                    literal_boost_stoplist=boost_stoplist,
                )

        async def _widen_pass(index: int, subtopic: str) -> GateQueryResult:
            """step2 加宽召回重排（REQ-073/A59 zone-OQ-04，与 fast 同形）：per_query_top_k
            ×mult 且 rerank 截取同步放宽到 `min(widen_rerank_cap, kb_fuse_top_k)`；
            其余参数与首轮同源（deep 探针管线与 fast 同一 retrieve_top_k_single_query，
            无形态差异——零降级方案需求）。**P2-2/P3-7（deep 侧同修）**：共享 literal
            task 的该子课题 outcome 传入加宽轮（done 才放行）→ W3 boost 与首轮同一
            口径（扩档若未来补字面验证须同步 boost，防两轮两套标记面）。
            """
            async with semaphore:
                return await retrieve_top_k_single_query(
                    retriever,
                    subtopic,
                    user_id=state.get("user_id"),
                    query_index=index,
                    es_on=es_on,
                    vec_on=vec_on,
                    per_query_top_k=base_top_k * zones_cfg.widen_top_k_mult,
                    rrf_k=base_rrf_k,
                    kb_fuse_top_k=base_fuse_top_k,
                    type_weights=weights,
                    dual_channel_timeout_s=dual_timeout,
                    rerank_alias=rerank_alias,
                    rerank_timeout_s=rerank_timeout,
                    preview_rerank_cap=min(zones_cfg.widen_rerank_cap, base_fuse_top_k),
                    noise_floor=hitl.get("noise_floor"),
                    guards=guard_cfg,
                    # P2-2 修复（deep 同修）：共享 literal task 该子课题 outcome
                    # （done 才放行；同一 task+index await 幂等）
                    literal_vet=(
                        _PendingLiteralVet(literal_task, index)
                        if literal_task is not None and literal_task.done()
                        else None
                    ),
                    rerank_input=rerank_mode,
                    rerank_content_max_chars=rerank_max_chars,
                    merge_group_keep=merge_keys.merge_group_keep,
                    merge_image_exempt=merge_keys.merge_image_exempt,
                    sibling_attach_max=merge_keys.sibling_attach_max,
                    literal_boost_enabled=boost_enabled,
                    literal_boost_action=boost_action,
                    literal_boost_stoplist=boost_stoplist,
                )

        results = list(await asyncio.gather(*(_one(i, s) for i, s in enumerate(subtopics))))
    except Exception as exc:  # noqa: BLE001 —— 门内代码异常回落现状（R38 不判无）
        AgentLog(
            message=f"deep_kb_gate 门内异常回落现状：{type(exc).__name__}",
            graph="deep",
            node="kb_gate",
        ).warning()
        return {
            "kb_gate_action": "hybrid",
            "errors": [_gate_error("hitl_gate_error", {"stage": "kb_gate"})],
        }
    finally:
        # 并发共享 task：扇出异常/取消时收口共享字面验证任务（成功路径各子问题已 await）
        if literal_task is not None:
            _settle_pending_literal_task(literal_task)
    gate_ms = int((perf_counter() - started) * 1000)

    if any(result.status == "channel_failed" for result in results):
        AgentLog(
            message="deep_kb_gate 子课题通道全败回落现状（不判无）",
            graph="deep",
            node="kb_gate",
        ).warning()
        return {
            "kb_gate_action": "hybrid",
            "errors": [_gate_error("hitl_gate_error", {"stage": "kb_gate"})],
        }

    subqueries: list[dict[str, Any]] = []
    for index, result in enumerate(results):
        entry: dict[str, Any] = {"query_index": index, "top_k_count": result.top_k_count}
        if result.top1_rerank is not None:
            entry["top1_score"] = result.top1_rerank
        # v1.24 向量腿落痕（两门同构；无值省略键——不置 null 不伪造）
        if result.top1_vector_sim is not None:
            entry["top1_vector_sim"] = result.top1_vector_sim
        # v1.32 字面验证落痕（两门同构；未启用时两键均省略）
        if result.literal_vet is not None:
            entry["literal_vet"] = result.literal_vet
            entry["term_count"] = result.literal_term_count
        subqueries.append(entry)
    # ---- 门三段置信带判定与升级阶梯（REQ-073/A59 批次 3——deep 同构 fast；
    # 仅 zones.enabled，否则现状二值逐字节 G3）。shadow 期分区与阶梯真跑、只记
    # 反事实不改行为（plan §6）。----
    zones_block: dict[str, Any] | None = None
    audit_subqueries: list[dict[str, Any]] = subqueries
    enriched_results: list[GateQueryResult] = list(results)
    round_after: str | None = None
    final_zones: list[str] | None = None
    if zones_cfg.enabled:
        _, step1_stoplist = _literal_vet_params(hitl.get("literal_vet"))
        judgement = await _evaluate_zones_ladder(
            results=results,
            queries=subtopics,
            zones_cfg=zones_cfg,
            widen_pass=_widen_pass,
            node_label="deep_kb_gate",
            graph="deep",
            stoplist=step1_stoplist,  # P2-9：与 _run_literal_vet 同源停用词
        )
        enriched_results = judgement.results
        round_after = judgement.round_after
        final_zones = judgement.final_zones
        zones_block = judgement.block
        # subqueries 审计副本（带 zone?/zone_src?——仅进审计 payload，不进 SSE 帧）
        audit_subqueries = []
        for idx, sub in enumerate(subqueries):
            enriched = dict(sub)
            enriched["zone_src"] = judgement.zone_srcs[idx]
            if judgement.final_zones[idx] != _ZONE_EMPTY:
                enriched["zone"] = judgement.final_zones[idx]
            audit_subqueries.append(enriched)

    # 全空判定：enforce 取阶梯后轮级分区；shadow 一律取首轮（评审 P1-2 反事实纪律）
    if zones_cfg.enabled and not shadow:
        all_empty = round_after == ZONE_NO_HIT
    else:
        all_empty = all(result.top_k_count == 0 for result in results)
    verdict = "no_hit" if all_empty else "has_hit"

    def _recovery_payload(
        kb_candidates: list[dict[str, Any]],
        zones: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """阶段 2 恢复载荷（await 形态；pure_kb 无阶段 2 不构造——deep 无 candidates
        注入通道）。**修复轮 P1-4**：可选 `zones` 快照（enforce 标定全态可读；
        `schema_version=1` 不变——键可省，关闭时整键省略=存量形态）。"""
        payload: dict[str, Any] = {
            "schema_version": GATE_PAYLOAD_SCHEMA_VERSION,
            "rewritten_queries": subtopics,
            "query_type": query_type,
            "time_range": state.get("time_range"),
            "query_lang": state.get("query_lang"),
            "kb_candidates": kb_candidates,
            # R30 兼容扩展：planner 产物持久化（阶段 2 跳过 planner——ARCH §4.2
            # 分期注「planner 产物（subtopics/outline，体量小）持久化进 gate_payload」；
            # schema_version=1 不变——data-model §1.20 :622 planner? 预留键承载）；
            # M4 批次 1 段 2：needs_code_exec 随载荷持久化（HITL 门轮阶段 2 恢复
            # 不丢计算信号——route_guards 双开关门第三条件，代码执行可选段恢复面）
            "planner": {
                "subtopics": subtopics,
                "outline": outline,
                "needs_code_exec": bool(state.get("needs_code_exec")),
            },
        }
        if isinstance(zones, Mapping) and zones.get("enabled") is True:
            payload["zones"] = dict(zones)
        return payload

    errors: list[dict[str, Any]] = []
    payload: dict[str, Any] | None = None
    pure_choice: str | None = None
    popup_results: list[GateQueryResult] = results
    if zones_cfg.enabled and not shadow and final_zones is not None:
        popup_results = [
            result
            for result, zone in zip(enriched_results, final_zones)
            if zone != _ZONE_EMPTY
        ]
    if zones_cfg.enabled and not shadow:
        # enforce 三段置信带三出（PRD REQ-073 用户表；deep：pure 直送 research；
        # 轮级保守聚合——全部子课题 pure 才直答）
        if round_after == ZONE_PURE:
            action = "pure_kb"
            # deep 无 candidates 注入通道/无图片消费面（fast 专用，既有裁决）——
            # 只置内部 kb_only 语义：resolve_tool_scope → web 工具桩化（R36 既有机制，
            # 零新增）；deep_route_after_gate 非 await 即 research（零路由改动）。
            pure_choice = "kb_only"
        elif round_after == ZONE_NO_HIT:
            action = "web_only"
            errors.append(_gate_error("hitl_no_hit", {"subqueries": subqueries}))
        else:  # gray / low（阶梯关或阶梯失败仍低带）→ 弹窗
            action = "await"
            payload = _recovery_payload(
                _dedupe_candidates(popup_results), zones=zones_block
            )
    elif zones_cfg.enabled and shadow:
        # shadow：行为一律现状 hybrid（分区/阶梯只落痕）；payload 形态沿 has_hit
        action = "hybrid"
        if not all_empty:
            payload = _recovery_payload(_dedupe_candidates(results))
    elif all_empty:
        action = "hybrid" if shadow else "web_only"
        if not shadow:
            errors.append(_gate_error("hitl_no_hit", {"subqueries": subqueries}))
        payload = None  # no_hit 轻量无载荷（data-model §1.20 gate_payload null）
    else:
        action = "hybrid" if shadow else "await"
        payload = _recovery_payload(_dedupe_candidates(results))

    # 判定面留痕帧（deep 侧 plan 帧——api.md §7.4:1723 挂账注批次 4 契约增量随批钉正）
    emit_stage(
        "plan",
        "done",
        extra={
            "hitl": {
                "gate": "shadow" if shadow else "triggered",
                "verdict": verdict,
                "subqueries": subqueries,
                "gate_ms": gate_ms,
            }
        },
    )

    update: dict[str, Any] = {
        "kb_gate_action": action,
        "kb_gate_verdict": verdict,
        "kb_gate_subqueries": subqueries,
        "kb_gate_ms": gate_ms,
        # v1.24 审计形态（deep 门同构；mode 硬编码本门标识；zones 键仅启用时带）
        "kb_gate_audit": _audit_payload(
            mode="deep",
            gate="shadow" if shadow else "triggered",
            verdict=verdict,
            subqueries=audit_subqueries,
            gate_ms=gate_ms,
            query_type=_audit_query_type(state.get("query_type")),
            noise_floor=hitl.get("noise_floor"),
            literal_vet=hitl.get("literal_vet"),
            zones=zones_block,
        ),
    }
    if pure_choice is not None:
        # pure 直送 research（zone-OQ-12 同裁决）：内部 kb_only 语义供子代理工具桩化
        # 消费；不写 candidates（deep 无该通道）。
        update["approval_choice"] = pure_choice
    if not all_empty:
        update["kb_gate_previews"] = _materialize_previews(
            popup_results,  # enforce 面剔除阶梯降格子问题（P2-6）；其余沿首轮
            preview_count=preview_count,
            preview_chars=preview_chars,
        )
        update["kb_gate_payload"] = payload
    else:
        update["kb_gate_previews"] = []
        update["kb_gate_payload"] = None
    if errors:
        update["errors"] = errors
    return update
