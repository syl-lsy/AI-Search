"""轮次运行时（B2）：ThreadScheduler 四策略调度 + TurnRunner 事件翻译管线。

单文件承载（ARCH §3.1 turn_service 行）：同线程并发提问四策略（REQ-042/ADR-010）、
开图（桩主图单例）、消费图事件流 → SSE 事件 + 落库、取消/失败/超时收口。

契约锚点（实现语义逐条对齐，勿凭直觉改）：
- **决策矩阵**（api.md §0 / ADR-010）：reject=存在未终态轮（running/queued；pending
  瞬时态并入 running 判定）即 409001；enqueue=有 running 无 queued → status=queued
  入队（per-thread 深度上限 1=代码常量 QUEUE_DEPTH_LIMIT，排队位已满 409001）；
  interrupt/rollback=有 running 则打断（cancel_reason=superseded/rolled_back，新轮
  先置 queued 等旧轮 canceled 后启动，「立即」=不经排队），无 running 退化 enqueue
  语义（队满 409001）；缺省 policy 取 AssetSnapshot 的 turn.default_on_conflict
  （进程内捕获为执行依据、不落库，热更仅对新提交生效）；
- **TurnRunner 短事务例外**（ARCH §6.1 事务边界条）：自持 session factory，每次
  持久化开短事务（写入即 commit 即归还连接）；图运行是脱离请求生命周期的独立任务；
- **事件翻译**（ARCH §6.1 + agent/graphs/signals.py 约定）：
  main_graph.astream(stream_mode=["messages","updates","custom"], subgraphs=True)；
  custom 通道 payload type ∈ stage/sources/images 一对一翻译，context_compact
  只发布不落库（M2 批次 1，api.md §7.2 v1.3）；B4 真模型后 token/thinking 走
  messages 流增量（mode 感知放行门控：fast 仅 synthesis、deep 仅 writer 顶层帧）；
  stage/sources/images/done/error 以**发布盖章的同一 seq** 落 turn_events
  （payload=去 envelope 冗余字段后的业务字段）；token/thinking/context_compact
  只发布不落库（ADR-003 第 4 条）；done 由 TurnRunner 终态落库后自发布（图不发 done）；
- **终态不变式**：先落 turns（status/answer_md/timing/usage/finished_at/duration_ms/
  error/cancel_reason）再 publish done（「事件到达时 2.5 已可对账」，§7.2）；
  duration 口径=「提交→done」（finished_at − created_at，data-model.md §1.3）；
- **失败路径**：error 事件（500001 兜底 / 500301 硬超时熔断 / 403002 内容安全拒绝
  ——B13 两层拦截同形上抛，error.message=类别化拒答话术）+ turns.status=failed +
  EventBus.close_channel（api.md §7.2 error 条目「直接关闭」口径 + 修 failed 轮
  缓冲永不清收的泄漏）；打断/取消不是故障——绝不产生 error 事件；
- **协作式取消**：cancel 置进程内标志，图循环在每个事件边界感知（B2 桩图节点间
  即边界；B3 guards 节点边界感知实装后同语义）；queued 轮取消=立即出队+终态
  canceled（cancel_reason=user，不经节点边界）。

生命周期：main.py lifespan（B2 接线）调 start_thread_scheduler()；路由层经
get_thread_scheduler() 消费（未启动 fail-fast，与 event_bus/config_center 同型）。
"""

from __future__ import annotations

import asyncio
import re
import uuid
from contextlib import asynccontextmanager
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any, cast, get_args

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.graphs.deep_regenerate import (
    graph as deep_regenerate_graph,
)
from app.agent.graphs.deep_regenerate import (
    has_writer_fallback,
    is_writer_fallback_digest,
)
from app.agent.graphs.main import graph as main_graph
from app.agent.graphs.regenerate import graph as regenerate_graph
from app.agent.guards import ContentRejectedError, TurnCanceledSignal, TurnDeadline
from app.agent.mode import first_stage_key_for_mode, is_deep_mode, is_fast_mode, is_travel_mode
from app.agent.travel_middleware import ToolCallRecorder
from app.agent.nodes.synthesis import SynthesisError, SynthesisFallback
from app.agent.decision_client import resolve_shadow_collect
from app.agent.safety import SafetyConfig, detect_pii, load_safety_config, sanitize
from app.agent.state import QueryType
from app.agent.tools.registry import SearchChainUnavailable, ToolRegistry, get_tools_registry
from app.agent.tools.url_reader import _neutralize_content
from app.config_center import AssetSnapshot, get_asset_center
from app.core.logger import AgentLog
from app.core.observability import UsageCollector, build_turn_callbacks
from app.db.models import (
    DecisionDivergenceSample,
    Source,
    Thread,
    Turn,
    TurnApproval,
    TurnEvent,
    TurnFeedback,
    TurnImage,
    TurnIntake,
)
from app.db.models.approval import (
    APPROVAL_CHOICES,
    GATE_PAYLOAD_SCHEMA_VERSION,
    TRIP_APPROVAL_CHOICES,
    TRIP_GATE_KIND,
    TRIP_GATE_PAYLOAD_SCHEMA_VERSION,
)
from app.db.session import get_session_factory
from app.services import vision_service
from app.agent.vision_note import build_vision_note_block
from app.services.decision_divergence import build_sample, enum_violations
from app.services.eval_capture import current_capture_sink, current_tool_override, wrap_tools_registry
from app.services.turn_diagnostics import aggregate_diagnostics, rebuild_errors
from app.exception import (
    ApprovalConflictException,
    BadRequestException,
    ConflictException,
    NotFoundException,
    TurnNotRegenerableException,
    TurnTerminalException,
)
from app.schemas.common import SearchMode, TurnStatus
from pydantic import ValidationError

from app.schemas.turn import (
    AttachedImage,
    CancelReason,
    DegradedReason,
    ImageBrief,
    SourceBrief,
    StageBrief,
    StageKey,
    StageStatus,
    SourceType,
    TurnDetail,
    TurnDiagnostic,
    TurnError,
    UsageBrief,
)
from app.services.event_bus import EventBus, SseEvent, get_event_bus
from app.utils.history_recall import (
    HISTORY_RECALL_RECENT_ANSWER_CHARS,
    extract_answer_skeleton,
)
from app.agent.nodes.travel_intake import (
    build_assist_brief,
    resolve_intake_config,
)
from app.agent.nodes.travel_orchestrate import _assemble_plan
from app.agent.memory.short_memory import (
    ADR_M3_ANSWER_HEAD_CHARS,
    history_window_from_messages,
    window_turns_from_spec,
)
from app.db.langgraph_store import get_checkpointer
from app.services.memory_service import InjectionPack, InventoryPack, MemoryService
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage
from langgraph._internal._constants import CONFIG_KEY_CHECKPOINTER
from app.services.followups_service import (
    FOLLOWUPS_SOURCES_MAX,
    FollowupsSettings,
    generate_followups,
    resolve_followups_settings,
    should_generate_followups,
)

__all__ = [
    "ACTIVE_STATUSES",
    "FINAL_STATUSES",
    "QUEUE_DEPTH_LIMIT",
    "REGENERABLE_MODES",
    "REGENERABLE_STATUSES",
    "SubmitDecision",
    "ThreadScheduler",
    "decide_on_submit",
    "detect_query_lang",
    "ensure_turn_owner",
    "get_thread_scheduler",
    "get_turn_detail",
    "resolve_chat_model",
    "seed_seq_from_db",
    "start_thread_scheduler",
]

# 轮次状态口径（data-model.md §1.3 status 枚举）
ACTIVE_STATUSES = ("pending", "running")  # 运行占用判定：pending 瞬时态并入 running（api.md §0）
QUEUED_STATUS = "queued"
FINAL_STATUSES = ("completed", "degraded", "failed", "canceled")

# B22 HITL 审批门挂起态（data-model.md §1.3 v1.23 第 8 值，api.md §2.5 v1.37）：
# 占线（计入 409001 未终态集——后接线批次语义）/无协程（**不在** ACTIVE_STATUSES——
# ACTIVE 的每个消费者都假定「有协程在跑」（登记取消标志、等节点边界感知），awaiting
# 态没有协程，混进去会让取消标志永远没人 pop；取消与打断均为直接落库收尾）/孤儿清理
# 豁免（main.py _ORPHAN_TURN_STATUSES 不含本态——合法挂起态由审批超时扫描器收口）。
AWAITING_APPROVAL_STATUS = "awaiting_approval"

# B22 审批行超时收口缺省策略（api.md §7.4:1082「timeout 收口=缺省策略值 hybrid 对应
# both」；on_timeout 自 collect_expired_approvals 读轮级 spec 快照解析——_resolve_on_timeout
# hybrid 缺省/cancel/非法回落，cancel 分支=审批行 canceled(decided_by=timeout)+
# 轮收口 canceled(cancel_reason=timeout，api.md §2.5 v1.38)+done 帧关通道）
APPROVAL_TIMEOUT_CHOICE = "both"
APPROVAL_TIMEOUT_DECIDED_BY = "timeout"

# travel 批次 5 双门常量（钉定书 §四；配置三分法——纯逻辑/缺省值面）：
# travel.approval.on_timeout 值域 {cancel}（红线=裁决门禁止静默放行，nacos-config
# validator 枚举校验在位——运行面第二道防线回落 cancel）；timeout_s 钉值 600；
# travel.intake.ask_continue_timeout_s 缺省 300（OQ-14「提问后继续」开启窗）。
TRAVEL_APPROVAL_ON_TIMEOUT = "cancel"
TRAVEL_APPROVAL_TIMEOUT_S = 600
TRAVEL_INTAKE_ASK_CONTINUE_TIMEOUT_S = 300

#: OQ-16 域序（K9 map 键序——四域卡 list 注入顺序；TRAVEL_ROLES agent 面常量的
#: services 侧镜像，防 nodes→services 反向 import）
TRAVEL_DOMAIN_ORDER = ("transport", "hotel", "attraction", "dining")


def _classify_repeat_decision(
    *,
    recorded_status: str | None,
    recorded_choice: str | None,
    recorded_decided_by: str | None,
    submitted_choice: str,
) -> str:
    """审批重复提交判读（api.md §2.13 幂等语义，纯函数零 IO）。

    返回 `"idempotent"`（同轮同 choice 且已记录裁决为用户裁决 → 幂等 200 返回已
    记录裁决）或 `"conflict"`（409008）。

    **具体条覆盖一般条**：「同 choice 幂等 200」仅适用于 `decided_by=user` 的已
    记录裁决；「超时后再到的人为裁决 → 409008（轮已不在 awaiting）」是契约显式
    具体条——超时/取消/shadow/no_hit 等任何非用户裁决记录一律 conflict，即使用
    户这次提交的 choice 与记录值相同（超时收口 choice=both 是缺省策略值，不是
    用户的裁决表达）。
    """
    if (
        recorded_status == "approved"
        and recorded_decided_by == "user"
        and recorded_choice == submitted_choice
    ):
        return "idempotent"
    return "conflict"


def _resolve_on_timeout(hitl_section: Mapping[str, Any] | None) -> str:
    """hitl.on_timeout 解析（nacos-config §3 hitl.on_timeout 枚举 hybrid|cancel）。

    缺省/节缺失/键缺失 → "hybrid"（答比丢弃好，hitl-OQ-13）；非法值（枚举外/
    非字符串形态）→ 回落 "hybrid"——validator 枚举外拒收之外的运行面第二道防线
    （与 _floor_params 同型兜底判读）。"""
    value = (hitl_section or {}).get("on_timeout") if isinstance(hitl_section, Mapping) else None
    return value if value in ("hybrid", "cancel") else "hybrid"


# ---- travel 批次 5 双门纯逻辑 helpers（钉定书 §四.1/§四.3/§四.6——纯函数零 IO，
# ---- unit 直测面 test_travel_gate_service.py）----


def _resolve_gate_kind(gate_payload: Any) -> str:
    """审批行 gate_payload.kind 行级判读（K6——「仅 gate_kind=trip_approval 轮合法」
    的落地载体）：``"kb"|"trip_approval"|"unknown"``。None/无 kind 键=B22 KB 形态
    （kind 键可省——api.md §7.2 键可省先例）；未知 kind=脏数据（decide 面防御 400001）。
    """
    if not isinstance(gate_payload, Mapping):
        return "kb"
    kind = gate_payload.get("kind")
    if kind is None:
        return "kb"
    return "trip_approval" if kind == TRIP_GATE_KIND else "unknown"


def _classify_resume_payload(payload: Mapping[str, Any]) -> str:
    """resume R30 分派表（K5 批次 5 第一优先实现缝——钉定书 §四.6 硬钉）：

    现行单值相等判读会把 travel v2 载荷落 failed，必须扩 kind/schema_version 分派：
    - ``v1 ∧ 无 kind ∧ 非 audit`` → "kb"（B22 形态既有路径逐字节）；
    - ``v2 ∧ kind=="trip_approval"`` → "trip_approval"（travel 重建链）；
    - 其余组合 → "unknown"（``_fail_resumed_payload`` 500001「读不懂不猜」R30）。
    """
    version = payload.get("schema_version")
    kind = payload.get("kind")
    if version == GATE_PAYLOAD_SCHEMA_VERSION and kind is None and payload.get("form") != "audit":
        return "kb"
    if version == TRIP_GATE_PAYLOAD_SCHEMA_VERSION and kind == TRIP_GATE_KIND:
        return "trip_approval"
    return "unknown"


class _ApprovalGateAlreadyResolvedError(Exception):
    """open_approval 幂等防撞信号（内部流程异常，非 REST 错误面）：

    同 turn 审批行已存在且**非 pending**（approved/expired/canceled/shadow/no_hit）
    ——唯一约束 ``uq_turn_approvals_turn`` 只是最后防线：不得靠 INSERT 撞约束暴露，
    也不得覆写既有裁决行。open_approval 在动 turns 状态前即上抛本信号；挂起收口方
    （``_finish_awaiting`` / ``_finish_trip_approval_awaiting``）捕获后按既有裁决语义
    处理（可续跑→重进阶段 2 重建链；取消→canceled 终态；审计态=不变式破坏）。
    """

    def __init__(
        self,
        *,
        status: str,
        choice: str | None,
        decided_by: str | None,
        gate_payload: dict[str, Any] | None,
    ) -> None:
        super().__init__(
            f"approval row already exists and is not pending: status={status!r} choice={choice!r}"
        )
        self.status = status
        self.choice = choice
        self.decided_by = decided_by
        self.gate_payload = gate_payload


def _validate_travel_decision(
    *,
    gate_kind: str,
    choice: str,
    selection: str | None,
    gate_payload: Any,
) -> None:
    """travel 批次 5 choice×selection 校验矩阵（api.md §2.13 :482 逐字——合法 None
    返回，违规 raise BadRequestException 400001）：

    - **跨模式混用一律 400001**：KB 门轮（kind=None）提交 travel 三值、travel 门轮
      提交 B22 四值同落本码；KB 门轮携带 selection→400001（B22 门轮请求体形状逐字
      节不变 G3）；unknown kind=脏数据防御 400001；
    - travel 门：``adjust``→selection 必填 ∧ ∈ ``gate_payload.transport_options[].
      option_id``；``approve|cancel`` 携带 selection→400001。
    """
    if gate_kind == "kb":
        if choice not in APPROVAL_CHOICES or selection is not None:
            raise BadRequestException(
                "审批选项非法",
                detail=(
                    f"KB 门轮 choice={choice!r} ∉ {APPROVAL_CHOICES} 或携带 selection"
                    "（跨模式混用一律 400001——api.md §2.13）"
                ),
            )
        return
    options: list[str] = []
    if isinstance(gate_payload, Mapping):
        raw_options = gate_payload.get("transport_options")
        if isinstance(raw_options, list):
            options = [
                str(entry.get("option_id"))
                for entry in raw_options
                if isinstance(entry, Mapping) and entry.get("option_id") is not None
            ]
    if choice not in TRIP_APPROVAL_CHOICES or selection is not None and choice != "adjust":
        raise BadRequestException(
            "审批选项非法",
            detail=(
                f"trip_approval 门轮 choice={choice!r} ∉ {TRIP_APPROVAL_CHOICES}"
                " 或非 adjust 携带 selection（api.md §2.13 travel 形态）"
            ),
        )
    if choice == "adjust":
        if not selection:
            raise BadRequestException(
                "缺少 selection",
                detail="choice=adjust 时 selection 必填（transport_options[].option_id）",
            )
        if selection not in options:
            raise BadRequestException(
                "selection 不在可选方案域",
                detail=f"selection={selection!r} ∉ transport_options[].option_id（{options}）",
            )


def _normalize_intake_value(value: Any) -> Any:
    """intake 答案值归一（brief.fields[].value 落库面 + 幂等比较面）：
    number → str（brief 值形态 string 主导）；string/string[] 原样。"""
    if isinstance(value, bool):  # bool 不入 number 域（Strict 同构防线）
        return value
    if isinstance(value, (int, float)):
        return str(value)
    return value


def _validate_intake_payload(
    *,
    answers: dict[str, Any],
    assist_fields: list[str],
    key_domain: set[str],
) -> tuple[dict[str, Any], list[str]]:
    """intake 提交校验（服务层第二道——pydantic 第一道之外，api.md §2.15 逐字）：

    - answers 键 ⊆ 注册表键域（键域按该轮挂起时 registry_version 代次——调用方供料）；
    - 值 ∈ ``string|number|string[]``（bool 拒收——Strict 同构）；
    - assist_fields 同域；两键集交集必须空。违规→BadRequestException（400001）。
    返回归一后 (answers, assist_fields)。
    """
    for key, value in answers.items():
        if key not in key_domain:
            raise BadRequestException(
                "answers 键不在字段注册表",
                detail=f"answers[{key!r}] ∉ 注册表键域（{sorted(key_domain)}）",
            )
        if isinstance(value, bool) or not isinstance(value, (str, int, float, list)):
            raise BadRequestException(
                "answers 值类型非法",
                detail=f"answers[{key!r}] 值类型 {type(value).__name__} ∉ string|number|string[]",
            )
        if isinstance(value, list) and not all(isinstance(item, str) for item in value):
            raise BadRequestException(
                "answers 数组值类型非法",
                detail=f"answers[{key!r}] 数组元素须全为 string",
            )
    for key in assist_fields:
        if key not in key_domain:
            raise BadRequestException(
                "assist_fields 键不在字段注册表",
                detail=f"assist_fields[{key!r}] ∉ 注册表键域（{sorted(key_domain)}）",
            )
    overlap = sorted(set(answers) & set(assist_fields))
    if overlap:
        raise BadRequestException(
            "assist_fields 与 answers 交集必须为空",
            detail=f"assist_fields ∩ answers = {overlap}（api.md §2.15）",
        )
    normalized = {str(key): _normalize_intake_value(value) for key, value in answers.items()}
    return normalized, [str(key) for key in assist_fields]


def _intake_submission_matches_brief(
    *, answers: dict[str, Any], assist_fields: list[str], brief: Mapping[str, Any]
) -> bool:
    """intake 幂等判读（api.md §2.15「同载荷深比较相等」的行载体重建面）：已合并
    brief 中 answers 键=source user 且值一致、assist_fields 键=source assist 即视为
    同载荷重复提交（brief 是提交合并的确定性结果源——TURN_INTAKES 行同形）。"""
    fields = brief.get("fields")
    if not isinstance(fields, Mapping):
        return False
    if not answers and not assist_fields:
        # 空载荷（两键皆缺）恒异载荷（api.md §2.15「异载荷→409008」——原始载荷非空
        # 时空载荷属异载荷，已收口行空载荷重复提交不判同载荷；pending 轮零答案提交
        # 是首趟合法路径，不经过本判读面）
        return False
    for key, value in answers.items():
        entry = fields.get(key)
        if not isinstance(entry, Mapping) or entry.get("source") != "user":
            return False
        if _normalize_intake_value(entry.get("value")) != _normalize_intake_value(value):
            return False
    for key in assist_fields:
        entry = fields.get(key)
        if not isinstance(entry, Mapping) or entry.get("source") != "assist":
            return False
    return True


def _contract_intake_brief(brief: Mapping[str, Any] | None) -> dict[str, Any]:
    """turn_intakes.brief 列载荷 → 契约形状归一（data-model §1.24 / api.md §2.5/§2.16
    「fields 条目 {value, source}」同形面——读取/发布统一出口）：

    - ``source`` 内部值 ``"l0"/"l1"`` → ``"extracted"``（L0/L1 自原问题抽取的契约
      三值形态；与节点事件侧 build_intake_requested_payload :448 同谓词——user/assist
      原样保留）；
    - ``confidence`` 内部键剥离（列契约形状不含——节点 L2 灰区判定面为内部消费）。

    防御性浅拷贝：非 Mapping 条目原样透传（不伪造键）；brief 非 Mapping → 空字典。
    """
    raw = dict(brief) if isinstance(brief, Mapping) else {}
    fields_raw = raw.get("fields")
    if isinstance(fields_raw, Mapping):
        fields: dict[str, Any] = {}
        for key, entry in fields_raw.items():
            if not isinstance(entry, Mapping):
                fields[str(key)] = entry
                continue
            source = str(entry.get("source") or "")
            fields[str(key)] = {
                "value": entry.get("value"),
                "source": source if source in ("user", "assist") else "extracted",
            }
        raw["fields"] = fields
    return raw


def domain_cards_map_to_list(cards_map: Any) -> list[dict[str, Any]]:
    """OQ-16 读侧形状转换（K9 双形状——DB 列=按域 map、state 键=list[dict] 条目带
    domain 键；data-model v1.49 :5「形状有意不同」）：map→list 注入，缺席/空域/畸形
    域跳过（=缺失域，orchestrate 分区重派）。"""
    if not isinstance(cards_map, Mapping):
        return []
    entries: list[dict[str, Any]] = []
    for domain in TRAVEL_DOMAIN_ORDER:
        card = cards_map.get(domain)
        if isinstance(card, Mapping) and card:
            entries.append({"domain": domain, "status": "ok", "card": dict(card)})
    return entries


def _note_limit(hitl_section: Mapping[str, Any] | None) -> int:
    """hitl.note_max_chars 运行面读取（评审遗留④批次 5 清偿——服务层真实消费该键，
    原实现硬编码 500 键不消费）。validator 值域 ge=100 le=1000（nacos-config §3
    v1.50）；畸形/越域回落缺省 500——validator 拒收之外的第二道防线（与
    _resolve_on_timeout/_floor_params 同型兜底判读）。"""
    value = (
        (hitl_section or {}).get("note_max_chars")
        if isinstance(hitl_section, Mapping)
        else None
    )
    if isinstance(value, bool) or not isinstance(value, int) or not (100 <= value <= 1000):
        return 500
    return value


def _merge_gate_hitl_extra(
    ctx: _RunContext, final_state: dict[str, Any]
) -> None:
    """门轮 rewrite 条目 extra.hitl 补写（评审 R2：timing 面 gate_ms 观测缺口）。

    背景：生产图 rewrite 节点先发自己的 stage(rewrite,done)（extra=strategy 等，
    fast_rewrite.py:712）被 _absorb_stage 合档；门节点第二帧（extra.hitl 含
    gate_ms，kb_gate.py）无 running 开档被 _absorb_stage 丢弃（`started is None
    → return`）——timing.stages 的 rewrite 条目缺 hitl、2.5 门段延迟观测面缺失。
    本函数在 TurnRunner 侧把判定面补写进 ctx.stages 已合档的 rewrite done 条目
    （timing 为 turns 列物化副本、TurnRunner 拥有——data-model §2 口径；SSE/
    turn_events 权威面不受影响，门节点第二帧照发〔契约 §7.2〕）。

    - 非门轮（kb_gate_verdict 不在 final_state——含 hybrid 回落/竞态防御）no-op；
    - 就地合并（setdefault extra浅合并——保留 rewrite/plan 自身 extra.strategy/
      subtopics 等键）；无对应 done 条目（防御形态）则 append 单条；
    - gate 形态按轮级 spec 快照 shadow 判定（门节点发射面同判据）；
    - **mode 感知目标条目（B22 批次 4）**：fast=rewrite 条目（现状逐字节）；deep=plan
      条目（deep 无 rewrite 面——判定帧归属门前的 planner 段，零伪 rewrite 条目）。"""
    verdict = final_state.get("kb_gate_verdict")
    if verdict is None:
        return
    hitl = (
        ctx.spec_payload.get("hitl")
        if isinstance(ctx.spec_payload, Mapping)
        else None
    )
    hitl = hitl if isinstance(hitl, Mapping) else {}
    hitl_extra = {
        "gate": "shadow" if hitl.get("shadow") is True else "triggered",
        "verdict": str(verdict),
        "subqueries": final_state.get("kb_gate_subqueries") or [],
        "gate_ms": final_state.get("kb_gate_ms"),
    }
    stage_key = first_stage_key_for_mode(str(getattr(ctx, "mode", "") or ""))
    for entry in ctx.stages:
        if (
            isinstance(entry, dict)
            and entry.get("stage_key") == stage_key
            and entry.get("status") == "done"
        ):
            extra = entry.setdefault("extra", {})
            extra["hitl"] = hitl_extra
            return
    ctx.stages.append(
        {"stage_key": stage_key, "status": "done", "extra": {"hitl": hitl_extra}}
    )


def _merge_override_hitl_extra(ctx: "_RunContext") -> None:
    """override 轮 stage 条目 extra.hitl 补写（v1.46 HITL 手动重选——机制同
    _merge_gate_hitl_extra R2 先例）。

    背景：rewrite/planner 节点先发自己的 stage(x, done)（被 _absorb_stage 合档），
    留痕第二帧（extra.hitl）无 running 开档被 _absorb_stage 丢弃（`started is None
    → return`）——SSE/turn_events 权威面不受影响（帧照发落库），但 timing.stages
    的条目缺 extra.hitl、§2.5 stages[].extra 重建面缺失。本函数在 TurnRunner 侧
    把留痕补写进 ctx.stages 已合档条目（就地合并保留 strategy/subtopics 等键）。

    - 非 override 轮（ctx.hitl_override None）no-op（G3 零键零成本）；
    - 载体条目 mode 感知：fast=rewrite 条目、deep=plan 条目（与发射载体一致）；
    - 无对应 done 条目（防御形态——节点发射缺失）则 append 单条；
    - 载荷与节点留痕帧逐字同形（emit_override_trace 同源判定）：{gate:'override',
      scope, origin:'manual_reselect'[, reselect_of]}——不带 verdict/subqueries/
      gate_ms 不伪造门数据。"""
    override = ctx.hitl_override
    if not override:
        return
    scope = str(override.get("scope") or "")
    if scope not in ("kb_only", "web_only", "both"):
        return
    hitl_extra: dict[str, Any] = {
        "gate": "override",
        "scope": scope,
        "origin": "manual_reselect",
    }
    reselect_of = override.get("reselect_of")
    if reselect_of:
        hitl_extra["reselect_of"] = str(reselect_of)
    stage_key = first_stage_key_for_mode(str(getattr(ctx, "mode", "") or ""))
    for entry in ctx.stages:
        if (
            isinstance(entry, dict)
            and entry.get("stage_key") == stage_key
            and entry.get("status") == "done"
        ):
            extra = entry.setdefault("extra", {})
            extra["hitl"] = hitl_extra
            return
    ctx.stages.append(
        {"stage_key": stage_key, "status": "done", "extra": {"hitl": hitl_extra}}
    )


def _uuid_or_404(value: str, kind: str) -> uuid.UUID:
    """UUID 解析守卫：非法形态按 404001 NotFoundException（不泄漏存在性——
    cancel_turn/regenerate_turn 同款判读收敛为 helper，审批面三方法共用）。"""
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise NotFoundException(
            f"{kind} 不存在", detail=f"非法 {kind} id：{value!r}"
        ) from exc


# M4 批次 3 vision 诊断码守卫（T12——非封闭枚举，合 `^[a-z0-9_]{1,64}$`；
# schemas/turn.py TurnDiagnostic docstring 同口径，不合者不落）
_VISION_DIAG_CODE_RE = re.compile(r"^[a-z0-9_]{1,64}$")
# 契约三码（api.md §2.5 v1.49 / §2.5 :301 逐字）
_VISION_DIAG_CODES = ("vision_failed", "vision_disabled", "vision_note_blocked")
# timing.vision / stage extra.vision 三键（api.md §2.5 v1.49 逐字——
# failed_images/prompt_tokens/completion_tokens 不进此面，usage 走 Langfuse 通道）
_VISION_TIMING_KEYS = ("image_count", "note_chars", "ms")


def _record_vision_diagnostic(ctx: "_RunContext", code: str) -> None:
    """runner 层 vision 诊断累积（contract 三码，stage=vision——合流给
    aggregate_diagnostics 去重聚合；条目形态={stage, reason}（聚合实现形态一——
    reason→code 映射），白名单两键投影在聚合面完成；不合码面守卫的值丢弃不落）。"""
    if code not in _VISION_DIAG_CODES or not _VISION_DIAG_CODE_RE.fullmatch(code):
        return
    ctx.vision_diagnostics.append({"stage": "vision", "reason": code})


def _merge_vision_stage_extra(ctx: "_RunContext", business: dict[str, Any]) -> None:
    """stage(rewrite|plan, done) 帧 extra.vision 补写（M4 批次 3——
    _merge_gate_hitl_extra :218 补写先例同构；观测载体=同帧 extra.vision 三键）。

    - `ctx.vision_extra` 不在场（无图轮/失败/disabled/过滤命中/恢复轮）no-op——
      G3 无图轮帧逐字节；
    - 仅 rewrite（fast）/plan（deep）done 帧并（首 stage 图前 running 帧不并）；
    - setdefault 浅合并（保留 rewrite 自身 extra.strategy/decision_shadow 与门轮
      extra.hitl 等键；vision 在场即本函数写入，防覆盖既有键）。
    """
    vision = ctx.vision_extra
    if not vision:
        return
    if str(business.get("stage_key")) not in ("rewrite", "plan"):
        return
    if str(business.get("status")) != "done":
        return
    extra = business.setdefault("extra", {})
    if isinstance(extra, dict):
        extra.setdefault("vision", dict(vision))

# regenerate 可进状态（api.md §2.12 v1.19 决策 12）：failed 且有来源同可重生成——
# 「degraded→running(regenerate)→进程崩溃→孤儿清理置 failed」使 failed-with-sources
# 可达，且语义安全（有来源即可只重跑 synthesis）；零源 failed 被 sources 条件拦截。
REGENERABLE_STATUSES = ("degraded", "failed")

# regenerate 可进模式（api.md §2.12 v1.28 前置第 3 条放开——REQ-063 deep 形态扩展）：
# fast（synthesis 微图）+ deep（deep_regenerate 微图，重放起点=write）双分支共用
# 同一前置判据/条件 UPDATE/错误面（409006 同码同路径零新分支）。
REGENERABLE_MODES = ("fast", "deep")

# per-thread 排队深度上限（PRD OQ-20，代码常量）：queued 存在即「排队位已满」→ 409001
QUEUE_DEPTH_LIMIT = 1

# followups 图外钩子排队延迟（2026-12-06 用户裁决；代码常量非 Nacos 键=零契约面）：
# done 后立即生成会与同线程下一轮 rewrite 抢本地 light 模型槽（背靠背提问最坏情况，
# P50 漂移成分之一）——先让行固定窗口再生成，时机换吞吐；生成仍在 done 之后，不计入
# P50/duration_ms（api.md §7.2 时延口径不变）。**保活窗口登记同步顺延本常量**（见
# expect_followups 调用点）：契约不变量「生成永不晚于窗口完成、无窗口关闭后事件悬挂」
# 在推迟后仍成立（窗口 = sse_hold_window_ms + 本延迟）。
_FOLLOWUPS_DEFER_SECONDS = 5.0


async def _defer_followups() -> None:
    """followups 钩子排队延迟（单测替换点；语义见 `_FOLLOWUPS_DEFER_SECONDS` 注释）。"""
    await asyncio.sleep(_FOLLOWUPS_DEFER_SECONDS)


# Nacos dataId（nacos-config.md：五 dataId 键名；TurnRunner 轮快照捕获）
_SPEC_DATA_ID = "ai_search.agent.spec.json"
_MAPPING_DATA_ID = "ai_search.model.mapping.json"
_MCP_DATA_ID = "ai_search.agent.mcp.json"

# spec 缺省兜底（TurnSpec 节缺失时组装层回落 reject 的同款内置口径）
_DEFAULT_POLICY = "reject"
# 轮级硬超时内置兜底（nacos-config §3 v1.25/v1.40，fast/deep 分档）：fast 60→120
# （2026-11-16 用户裁决②——P50 计时终点改为首个正文内容事件后正文时长释放，给 3000
# 字慢侧留余量）/ deep 300→600（2026-11-21 用户裁决——批次 6 探针 completed 轮
# 239.6s 距 guards 熔断点〔预算−45s≈255s〕仅 ~15s 余量，真深度研究贴顶；token_budget
# =500k 仍是独立成本硬护栏）；快照给值者优先，mode 未知回落 fast（与 guards
# _DEFAULT_LLM_TIMEOUT_S 同款回落口径）。travel=600（nacos-config.md §3 v1.77
# travel.turn_timeout_s 钉值——travel 批次 2 第一段字典前置行；关闸期轮不达此处）。
_DEFAULT_TURN_TIMEOUT_S: dict[str, float] = {"fast": 120.0, "deep": 600.0, "travel": 600.0}

# 历史装配窗口常量（HISTORY_WINDOW_TURNS=6 / HISTORY_ANSWER_HEAD_CHARS=200）已随
# M5 批次 2a ADR-M3 history 注入下线而废除：短期记忆改由 checkpointer messages 通道
# 管理（窗口=spec.memory.short_term.window_turns，缺省 3〔2026-12-06 用户裁决降档 6→3〕；
# 答案头=ADR-M3 沉淀口径 ≤500 chars——挂账「fast 追问 200 字重定窗」的新窗，见
# app/agent/memory/short_memory.py）。

# 历史纳入状态口径常量（_HISTORY_STATUSES）随 history_statement SQL 一并下线；
# 等价语义由沉淀/窗口两侧承担：AIMessage 只在 completed/degraded（含兜底）终态
# 沉淀（failed/无答案不沉淀）；窗口装配只取完整 (Human, AI) 配对（孤儿问句=未答轮
# 不产条目）；rolled_back 排除由取消路径不沉淀承担（rolled_back 轮内容回退语义）。

# REQ-017 父轮上下文（api.md §2.4 v1.28）：父轮 answer_md 摘要块字符预算——骨架形态
# （extract_answer_skeleton），预算与 history_recall 近轮预算同源（父轮即最近一轮）；
# URL 表行数随父轮 sources 行集（≤ fuse_rerank topN），块整体经 _sanitize_history_rows
# 同一脱敏管道。摘要有界、URL 表随行集有界 → 块自界（history_recall 6000 软顶之外
# 的 REQ-017 增量，M4 评测线观察）。
PARENT_CONTEXT_SUMMARY_CHARS = HISTORY_RECALL_RECENT_ANSWER_CHARS
# 父轮上下文装载体资格（api.md §2.4：上一深度轮 completed/degraded 时 fast 轮自动挂；
# 消费面同口径——仅终态父轮装载体，非终态/空答案父轮零注入零波及）。
_PARENT_CONTEXT_STATUSES = ("completed", "degraded")

# 父轮块「去引用锚点形态」（ARCH §6.5 v1.70 / api.md §2.4 v1.28）：父轮 answer_md 里的
# [n] 指向**父轮** ref_no，而 synthesis 的父轮扩展卡按本轮接续编号（[N+1..]，N 取决于
# 本轮 web_search 后的 fused 数量——TurnRunner 装配期不可预知）落库。呈现父轮编号会让
# 模型照引 → 答案文本与本轮 sources 的 ref_no 错位（§2.5 [n]↔ref_no 一一对应失效）。
# 故父轮块内只保留正文（数字锚点及其全角 ［n］ 变体一并覆盖，不呈现任何编号），编号一律
# 由本轮来源块承担；指引句把取号面指向「本轮来源列表」。
_CITATION_ANCHOR_RE = re.compile(r"[\[［]\s*\d{1,3}\s*[\]］]")
#: 父轮 URL 表表头兼引用指引（仅在父轮有来源行时追加）
# 限定语「（如本轮存在来源列表）」：parented direct/recall 轮按契约不扩供给面（零源轮，
# direct §2.5 sources[] 恒空、recall source_count=0）且 recall 变体禁 [n]（B12）——
# 绝对句式在这些轮次会误导模型取号；有来源列表的轮次该限定语不改变语义。
PARENT_SOURCE_GUIDANCE = (
    "该报告引用来源（父轮来源已并入本轮来源列表（如本轮存在来源列表），引用一律使用"
    "本轮来源列表的 [n] 编号，勿沿用上文报告中出现的编号；下表仅列 URL 供核对，不提供编号）："
)


def _strip_citation_anchors(text: str) -> str:
    """父轮块正文 → 去引用锚点形态（`[数字]` / `［数字］` 剔除，其余字符原样）。

    纯函数（零 IO / 零全局态）：只在父轮块装配面使用，本轮的 sources_block 与 synthesis
    引用核对口径零变化——编号重映射仍由供给面（synthesis `_parent_source_extension`
    的 [N+1..] 接续）承担。
    """
    return _CITATION_ANCHOR_RE.sub("", text)


#: 父轮 URL 表表行「单行化」控制字符清洗（与 deep_reflect._clean_list_item 同款
#: 判据：\x00-\x1f 覆盖 \r\n\t 与控制符，\x7f=DEL）——标题含换行会把一行表行拆成
#: 多行、把任意多行文本抬升为提示词正文（批次 7 评审 P2-2）
_TABLE_CELL_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _clean_table_cell(text: str) -> str:
    """父轮 URL 表标题单元格清洗（deep_reflect._clean_list_item 同款双标准收口）：

    外部一手内容（父轮 Source 行 title 源自搜索结果，非我方生成）经 history 块以
    `Q:/A:` 形态裸进 synthesis 提示词——本函数做三件事：①控制符/换行折叠为空格
    （防破表行结构 + 防多行文本抬升为提示词正文）；②`_neutralize_content` 包裹标记
    实体化（防伪造/提前闭合外部内容边界）；③剔除 `[n]`/`［n］` 引用锚点形态（防
    表行伪造本轮 ref_no 锚点——摘要块的 `_strip_citation_anchors` 不覆盖表行）。
    """
    folded = _TABLE_CELL_CTRL_RE.sub(" ", text)
    return _strip_citation_anchors(_neutralize_content(folded)).strip()


def _merge_graph_update(final_state: dict[str, Any], update: Mapping[str, Any]) -> None:
    """updates 帧合并（regenerate 微图终态面）：`errors` 键累积，其余键覆盖。

    stream_mode="updates" 帧是**节点原始返回**（增量）——图内 `DeepState.errors` 的
    `Annotated[list, add]` reducer 只在图通道内生效，TurnRunner 侧朴素 dict.update
    会让后帧整帧覆盖前帧标记（批次 7 评审 P2-1 实证：writer 帧 llm_call_failed 被
    fallback_done 帧 citation_out_of_range 覆盖 → 兜底轮误判 completed）。故 errors
    按 reducer 语义累积（非 list 值防御性忽略=零增量，与图内 add 空增量一致），其余
    键维持后者覆盖（answer_md 归一值等「最后一帧权威」语义不变）。
    """
    for key, value in update.items():
        if key == "errors":
            prior = final_state.get("errors")
            final_state["errors"] = [
                *(prior if isinstance(prior, list) else []),
                *(value if isinstance(value, list) else []),
            ]
        else:
            final_state[key] = value


# 中文判定阈值（PRD OQ-2：CJK 字符占比 ≥30% 判 zh——实现层常量，不进 Nacos）
CJK_RATIO_THRESHOLD = 0.30
# 方案A 词组级信号下限（2026-11-17 用户裁决）：query 存在 ≥2 连续 CJK 字符也判 zh
CJK_RUN_MIN = 2


class SubmitDecision(str, Enum):
    """同线程并发提交决策（api.md §0 四策略 + 空闲放行）。

    REJECT 值取 "reject_409001"：与策略枚举 reject（用户选择）区分——决策是矩阵
    产出（reject 策略遇未终态轮 / 任一策略队满），策略是请求入参。
    """

    PROCEED = "proceed"
    REJECT = "reject_409001"
    ENQUEUE = "enqueue"
    INTERRUPT = "interrupt"
    ROLLBACK = "rollback"


def decide_on_submit(
    policy: str, *, has_running: bool, has_queued: bool
) -> SubmitDecision:
    """四策略决策矩阵（纯函数，16 分支；单测穷举锁定）。

    入参：policy（请求侧 on_conflict 或快照缺省值）+ 该线程未终态轮的存在性
    （running 轮按 api.md §0 口径把 pending 并入 running 判定；queued 轮存在即
    排队位已满——QUEUE_DEPTH_LIMIT=1）。产出决策由 resolve 阶段执行（状态推进/
    打断登记/409001 抛出）。
    """
    if policy == "reject":
        return SubmitDecision.REJECT if (has_running or has_queued) else SubmitDecision.PROCEED
    if policy == "enqueue":
        if not has_running:
            # 无 running：空闲放行；仅剩 queued（队满）→ 409001（api.md「排队位已满」）
            return SubmitDecision.REJECT if has_queued else SubmitDecision.PROCEED
        return SubmitDecision.ENQUEUE if not has_queued else SubmitDecision.REJECT
    # interrupt / rollback：有 running → 打断当前轮；无 running 退化 enqueue 语义
    if has_running:
        return SubmitDecision.INTERRUPT if policy == "interrupt" else SubmitDecision.ROLLBACK
    return SubmitDecision.REJECT if has_queued else SubmitDecision.PROCEED


def resolve_chat_model(
    model_key: str | None, mapping: Mapping[str, Any]
) -> tuple[str, str]:
    """解析 (chat_model_key, model_name)：缺省用 chat.default；非法键 400001。

    - model 键域 = Nacos model.mapping.chat.options 键（api.md §2.1「以 GET /models
      返回为准」——静态 Literal 会与热更漂移，故运行期校验）；
    - model_name = options[key]（LiteLLM 别名，落 turns.model_name 可证 A10）；
    - 非法键 → BadRequestException（api.md §0 400001「请求参数错误」）。
    """
    chat = mapping.get("chat") or {}
    options: dict[str, str] = dict(chat.get("options") or {})
    key = model_key if model_key else chat.get("default")
    if not key or key not in options:
        raise BadRequestException(
            "请求参数错误",
            detail=f"model 键 {key!r} 不在 model.mapping.chat.options 键域",
        )
    return str(key), str(options[key])


def _is_cjk_char(ch: str) -> bool:
    """CJK 表意文字区段（统一表意 + 扩展 A/B——OQ-2「CJK 字符」的代码口径）。"""
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF  # CJK 统一表意文字
        or 0x3400 <= code <= 0x4DBF  # 扩展 A
        or 0x20000 <= code <= 0x2A6DF  # 扩展 B
    )


def detect_query_lang(query: str) -> str:
    """图启动前纯代码语言判定（ARCH §4.1 前置口径；PRD OQ-2）：
    zh ⇔ CJK 字符占比 ≥30% 或存在 ≥2 连续 CJK 字符（方案A，2026-11-17 用户裁决）。

    占比分母为非空白字符（空白不稀释占比）；空串/零有效字符回落 en。改写不改判——
    rewrite 节点不再判语言，直接消费注入值。

    取舍说明（方案A）：产品受众中文，混合技术题（如「DeepEval 如何具体集成到
    Langfuse 的 Python SDK？」CJK 占比仅 ~24%）的占比被英文术语稀释，出现中文
    词组（≥2 连续 CJK）即判中文；单 CJK 字符引用（"what does 爱 mean"）占比不足
    时仍判 en——「What does 汉堡 mean?」判 zh 是有意取舍。连续按原始串相邻计
    （任何非 CJK 字符（含空白与标点）都会打断连续段；「连续」字符沿用 _is_cjk_char 类定义）。
    """
    chars = [c for c in query if not c.isspace()]
    if not chars:
        return "en"
    cjk_count = sum(1 for c in chars if _is_cjk_char(c))
    if cjk_count / len(chars) >= CJK_RATIO_THRESHOLD:
        return "zh"
    # 方案A：扫描最长连续 CJK 段，≥2（中文词组级信号）即判 zh——早退等价于取 max
    run = 0
    for c in query:
        if _is_cjk_char(c):
            run += 1
            if run >= CJK_RUN_MIN:
                return "zh"
        else:
            run = 0
    return "en"


def _is_fast_synthesis_messages(namespace: Any, chunk_pair: Any) -> bool:
    """R14③ messages 过滤（§6.1）：仅 synthesis 节点增量放行（token/thinking 映射面）。

    实测运行形态（2026-11-11 主图壳探针，批次 5 R14①）：生产路径（main_graph +
    subgraphs=True）messages 帧 namespace 为子图段 `('fast:<run_id>',)`、节点标识在
    chunk metadata `langgraph_node`（="synthesis"）——按 metadata 判定、与 namespace
    形态无关（B3 探针的「namespace 为空」系子图直跑形态，两形态过滤器行为一致）。
    """
    meta = chunk_pair[1] if isinstance(chunk_pair, tuple) and len(chunk_pair) > 1 else None
    return isinstance(meta, Mapping) and meta.get("langgraph_node") == "synthesis"


def _is_deep_writer_messages(namespace: Any, chunk_pair: Any) -> bool:
    """R14③ deep 侧 messages 过滤（M2 批次 1，§6.1 mode 感知）：放行 deep 子图
    **顶层** writer 节点帧（namespace 单段 `('deep:<run_id>',)` 且
    metadata.langgraph_node=="writer"）；拦截其余——子代理嵌套帧（namespace 多段，
    即便内层节点也叫 writer）与其它节点帧零泄漏（R14③ 子代理 LLM 帧零泄漏）。

    writer 批次 4 才实装，先以模拟 namespace 单测锁语义（test_r14_cross_subgraph）。
    """
    if not (isinstance(namespace, tuple) and len(namespace) == 1):
        return False  # 零段（直跑）/多段（子代理嵌套）namespace 均非顶层帧
    meta = chunk_pair[1] if isinstance(chunk_pair, tuple) and len(chunk_pair) > 1 else None
    return isinstance(meta, Mapping) and meta.get("langgraph_node") == "writer"


def _is_regenerate_writer_messages(namespace: Any, chunk_pair: Any) -> bool:
    """regenerate deep 微图的 messages 放行门控：writer 节点帧（langgraph_node 判定，
    与 namespace 形态无关）。微图直跑顶层帧 namespace 为零段（()）——与主图壳嵌套
    委派的单段 `('deep:<run_id>',)` 形态不同；微图无子代理嵌套面（writer 单节点
    LLM 调用），多段帧结构性不产生，故此处按节点标识放行、不做段数过滤
    （_is_fast_synthesis_messages 同款口径——fast regenerate 微图既有先例）。"""
    meta = chunk_pair[1] if isinstance(chunk_pair, tuple) and len(chunk_pair) > 1 else None
    return isinstance(meta, Mapping) and meta.get("langgraph_node") == "writer"


def _messages_gate(
    mode: str, namespace: Any, chunk_pair: Any, *, regenerate: bool = False
) -> bool:
    """messages 帧放行门控（mode 感知，§6.1）：fast 仅 synthesis（口径不变零回退）；
    deep 仅 writer 顶层帧（writer 形态基线，M2 批次 1）；deep regenerate 微图直跑
    零段 namespace 的 writer 帧（regenerate 微图专用——常规 deep 门控段数判据不适用）。"""
    if regenerate and is_deep_mode(mode):
        return _is_regenerate_writer_messages(namespace, chunk_pair)
    if is_deep_mode(mode):
        return _is_deep_writer_messages(namespace, chunk_pair)
    return _is_fast_synthesis_messages(namespace, chunk_pair)


#: thinking delta 的 `stage_key` 值域（api.md §7.2 v1.52/v1.54，B23/REQ-070）：
#: messages 门控放行节点（fast synthesis / deep writer / regenerate 微图 writer）恒
#: `write`；`plan`（deep planner）/ `reflect`（deep reflect）自 v1.54 扩面经节点内
#: custom 通道可达——reflect 回路多次 LLM 调用**合并单段**，同 key 多段仅 regenerate
#: 跨独立运行出现（与 `_finalize_thinking_segment` docstring 同口径）。
#: **映射表是唯一来源**——不得透传 `langgraph_node`
#: 原名（子图节点名与 stage_key 枚举不同名）。
_THINKING_STAGE_KEYS: frozenset[str] = frozenset({"plan", "reflect", "write"})

#: messages 流放行节点的 stage_key（门控内节点语义统一 write——见上）
_MESSAGES_THINKING_STAGE_KEY = "write"

#: 单阶段段思考链聚合/落库上限（字符，64 KiB）——B23 修复轮 F1：模型 reasoning
#: 异常长时限制聚合帧与 turn_events 行体量；超限截断到本值并在聚合帧 payload 增
#: 可选键 `truncated: True`（键可省口径——未截断不出现，api.md §7.2 聚合帧钉注）。
#: 仅作用聚合/落库面；delta 帧流式展示维持原样（截断后由聚合帧整体替换收敛）。
_THINKING_SEGMENT_MAX_CHARS: int = 64 * 1024


def _finalize_thinking_segment(ctx: _RunContext, stage_key: str) -> None:
    """阶段段收口：把该 stage_key 当前缓冲并入 `thinking_segments`。

    段序定义 = `ctx.stages` 条目创建序（与 §2.5 `(stage_key, 段序)` 一一对应）；
    空缓冲零行（无思考链阶段段——模型未产思考 / 思考档关）。缓冲 pop 后清零，同 key
    后续段从头累积（同 key 多段仅 regenerate 跨独立运行出现；单次运行同 key 至多
    一个思考段，reflect 回路多次 LLM 调用合并单段——api.md §7.2 聚合帧钉注）。

    **长度帽（B23 修复轮 F1）**：content 超 `_THINKING_SEGMENT_MAX_CHARS` 截断到帽值，
    段条目增 `truncated: True`（`_publish_thinking_delta` 侧已按帽停止缓冲累积——
    防御合并后仍超帽的边界），WARN 留痕（stage_key/帽值，零内容回显）。

    段边界=stage 帧 done/failed（`_absorb_stage` 合档点）——**未收口段（无 done 帧，
    取消/超时中断中的当前段）不产聚合帧**：其无 stages 条目、2.5 无挂载点（同崩溃轮
    尾部思考链不可恢复口径，api.md §7.3 v1.52 恢复三口径③）。
    """
    chunks = ctx.thinking_buffers.pop(stage_key, [])
    ctx.thinking_buffer_chars.pop(stage_key, None)
    truncated = ctx.thinking_truncated.pop(stage_key, False)
    content = "".join(chunks)
    if len(content) > _THINKING_SEGMENT_MAX_CHARS:
        content = content[:_THINKING_SEGMENT_MAX_CHARS]
        truncated = True
    if not content:
        return
    segment: dict[str, Any] = {"stage_key": stage_key, "content": content}
    if truncated:
        segment["truncated"] = True
        AgentLog(
            message=(
                "思考链阶段段超限截断："
                f"stage_key={stage_key} cap={_THINKING_SEGMENT_MAX_CHARS} "
                f"kept={len(content)}"
            ),
            graph="turn_runner",
        ).warning()
    ctx.thinking_segments.append(segment)


def _discard_thinking_segment(ctx: _RunContext, stage_key: str) -> None:
    """丢弃该 stage_key 当前未收口缓冲（B23 修复轮 F1，synthesis 重试信号面）。

    重试的新物理尝试开始时清空——聚合帧只保留最终成功尝试的 reasoning；已发出的
    delta 帧不可撤回（聚合帧为终态权威值，前端整体替换收敛）。
    """
    ctx.thinking_buffers.pop(stage_key, None)
    ctx.thinking_buffer_chars.pop(stage_key, None)
    ctx.thinking_truncated.pop(stage_key, None)


def parent_sources_statement(parent_turn_id: str) -> Any:
    """父轮 sources 行集查询（REQ-017 引用映射供给面，api.md §2.4 v1.28）：
    `(ref_no, title, url, snippet, source_type, score)` 按 ref_no 序。

    全部条件参数绑定（`history_statement` 同风格，无字符串拼接）；ref_no 序保持
    父轮来源卡的原编号次序——synthesis 供给面扩展（[N+1..] 连续编号）依此对齐。
    """
    return (
        select(
            Source.ref_no,
            Source.title,
            Source.url,
            Source.snippet,
            Source.source_type,
            Source.score,
        )
        .where(Source.turn_id == uuid.UUID(parent_turn_id))
        .order_by(Source.ref_no.asc())
    )


async def backfill_source_snapshot_ids(
    session_factory: Any, turn_id: str, snapshots: Any
) -> int:
    """deep 轮终态快照回填（M2 批次 4——批次 2 注⑦闭合）：state.snapshots
    （url→snapshot_id，research record_snapshot 读后回写落 state）→ sources
    .snapshot_id（只补空——ref_no 账本与其余列零触碰；§2.5 snapshot_available 推导
    翻真、§5.1 快照查看可达）。

    **短事务例外**（铁律 10 同 TurnRunner 口径）：自管 commit——回填发生在轮终态
    （图完成、EventBus 收尾前的图外段），非请求级事务面。返回回填行数；畸形
    snapshot_id / 非本轮 URL / 已回填行防御跳过（幂等——二次调用零新增）。
    """
    pairs: list[tuple[str, uuid.UUID]] = []
    if isinstance(snapshots, list):
        for item in snapshots:
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            snapshot_id = item.get("snapshot_id")
            if not (isinstance(url, str) and url and isinstance(snapshot_id, str) and snapshot_id):
                continue
            try:
                snapshot_uuid = uuid.UUID(snapshot_id)
            except ValueError:
                continue  # 畸形 id 跳过（防御——state 键非契约校验面）
            pairs.append((url, snapshot_uuid))
    if not pairs:
        return 0
    turn_uuid = uuid.UUID(turn_id)
    filled = 0
    async with session_factory() as session:
        for url, snapshot_uuid in pairs:
            result = await session.execute(
                update(Source)
                .where(
                    Source.turn_id == turn_uuid,
                    Source.url == url,
                    Source.snapshot_id.is_(None),  # 只补空（幂等）
                )
                .values(snapshot_id=snapshot_uuid)
            )
            filled += result.rowcount or 0
        await session.commit()
    return filled


def _rebuild_images_briefs(image_event_row: TurnEvent | None) -> list[ImageBrief]:
    """turn_events images 行 → §2.5 images[]（api.md v1.12「自 turn_events 重建」）。

    payload["images"] 条目键可省形态透传（url 恒在；source_url/title/width/height
    缺值键由 ImageBrief 序列化省略——不置 null）；**KB 图 origin/ref_no 同形透传**
    （api.md v1.59——与 §7.2 事件条目同形；缺键=web 图零新键，G3；回看/刷新恢复
    出图一致性依赖此透传）；无行/无 payload/畸形条目（非 dict、缺 url、字段非法——
    含契约外 origin 值与 ref_no<1）静默跳过不拖垮回看面（同「契约 snippet 必填；
    来源行为空按空串呈现」的防御口径）。
    """
    if image_event_row is None:
        return []
    payload = image_event_row.payload if isinstance(image_event_row.payload, dict) else {}
    items = payload.get("images")
    if not isinstance(items, list):
        return []
    briefs: list[ImageBrief] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        try:
            briefs.append(ImageBrief.model_validate(entry))
        except ValidationError:
            continue  # 历史行畸形条目：跳过（重建不抛——回看面鲁棒性优先）
    return briefs


async def get_turn_detail(
    session: AsyncSession, turn_id: str, *, user_id: str
) -> TurnDetail:
    """轮次详情（api.md §2.5——回看/终态渲染唯一数据源）：归属校验 + ORM→DTO 映射。

    - 读请求级 session（get_db），只读不写，事务边界不变；进行中（running/queued）
      调用同样合法：返回已持久化部分（§2.5「进行中调用同样合法」）；
    - 归属校验：id+user 双条件（与 cancel_turn 同口径），不存在/越权/非法 UUID 一律
      404001「轮次不存在」（api.md §0 未找到与越权同码，不泄漏存在性）；
    - 推导字段（TurnDetail docstring 口径）：degraded=status==degraded；
      export_available=mode=deep 且 answer_md 非空 且 status∈{completed,degraded}
      （api.md v1.10 §2.5——判据与 §2.3 has_report 同源化）；
    - 分期口径（用户裁决 2026-11-08）：incognito 恒 false（M5 列）、kb_doc_id 恒
      null（M3 增列后接真实值）；snapshot_available 已随 0012/m2_deep 接真——
      判据 = source.snapshot_id 非空（§1.5 M2 增列，深度已读原文）；memory_hits 不返回
      （api.md §2.5「M5 及之前无此字段」，M6 随迁移再增）。
    - followups（REQ-046）与 feedback_helpful（REQ-057）：M2 批次 2 起真实值——
      前者直读 turns.followups（图外钩子异步回填，done 时刻可能仍 null）；后者查
      turn_feedback（UNIQUE(turn_id) 一轮一行，无行 = null = 未反馈）。
    - images：自该轮 turn_events 的 images 事件 payload 重建（api.md §2.5 v1.12——
      A6 批次 7 前置小修起真实值；轮内至多一次，防御多行取 seq 首见；条目键可省形态
      透传（缺值键不置 null，ImageBrief 序列化省略），历史畸形条目跳过不拖垮回看面；
      零 images 行 → 空数组）。**v1.59：KB 图 origin/ref_no 同形透传**（与 §7.2 事件
      条目同形——回看/刷新恢复出图一致性依赖此透传，缺键=web 图零新键）。
    - stages[].thinking（v1.52/v1.54 增，B23/REQ-070）：自 turn_events thinking
      **聚合行**（payload `{stage_key, content}`）按 (stage_key, 段序) 与 stages 条目
      一一对应重建；无匹配行/无思考链段省略键；进行中轮聚合行尚未写入 → 键不存在
      （思考链只经 SSE delta 帧承载）。stages[].label 缺则省略键（v1.52 钉正——
      不再写空串）。
    """
    try:
        turn_uuid = uuid.UUID(turn_id)
        user_uuid = uuid.UUID(user_id)
    except ValueError as exc:
        raise NotFoundException(
            "轮次不存在", detail=f"非法 turn/user id：{turn_id!r}"
        ) from exc
    stmt = select(Turn).where(Turn.id == turn_uuid, Turn.user_id == user_uuid)
    turn = (await session.scalars(stmt)).first()
    if turn is None:
        raise NotFoundException(
            "轮次不存在",
            detail=f"turn_id={turn_id} 不存在或不属于当前用户",
        )
    source_rows = (
        await session.scalars(
            select(Source).where(Source.turn_id == turn_uuid).order_by(Source.ref_no.asc())
        )
    ).all()
    image_event_row = (
        await session.scalars(
            select(TurnEvent)
            .where(TurnEvent.turn_id == turn_uuid, TurnEvent.event_type == "images")
            .order_by(TurnEvent.seq.asc())
        )
    ).first()  # 契约轮内至多一次（§7.2）；防御多行取 seq 首见
    # errors 重建源（§2.5 D4）：done 载荷可选键 diagnostics（安全聚合形态，发射侧
    # aggregate_diagnostics 产出）——取 seq 最大 done 行（regenerate 再收口以最新
    # 终态为权威）；零 done 行/载荷无键 → errors 键省略（serializer 弹 None）
    done_event_row = (
        await session.scalars(
            select(TurnEvent)
            .where(TurnEvent.turn_id == turn_uuid, TurnEvent.event_type == "done")
            .order_by(TurnEvent.seq.desc())
        )
    ).first()
    done_payload = (
        done_event_row.payload
        if done_event_row is not None and isinstance(done_event_row.payload, dict)
        else {}
    )
    _rebuilt_errors = rebuild_errors(done_payload.get("diagnostics"))
    errors_projection: list[TurnDiagnostic] | None = (
        [TurnDiagnostic(**item) for item in _rebuilt_errors] if _rebuilt_errors else None
    )
    # §2.5 artifacts 可选数组（v1.63 增，M7 REQ-075 评审修复轮 P1-4）：自 done 帧
    # payload 重建五键 briefs（落库随 done 既有子集——TurnRunner done_business 发射
    # 面，单元⑤）；非文件轮/shadow 轮/失败轮 done 载荷无键 → 键省略（serializer 弹
    # None——不置 null 不置空数组）；条目防御过滤（非 dict 丢弃，不伪造键）。
    _raw_artifacts = done_payload.get("artifacts")
    artifacts_projection: list[dict[str, Any]] | None = (
        [dict(item) for item in _raw_artifacts if isinstance(item, dict)]
        if isinstance(_raw_artifacts, list) and _raw_artifacts
        else None
    )
    # 轮反馈现值（§2.5 feedback_helpful）：UNIQUE(turn_id) 一轮一行 → 至多一行；
    # 无行 = null（未反馈）。独立小查询而非 join（回看面单查口径不受影响）
    feedback_helpful = (
        await session.scalars(
            select(TurnFeedback.helpful).where(TurnFeedback.turn_id == turn_uuid)
        )
    ).first()
    # B22 awaiting_ms（api.md §2.5 v1.37，REQ-069）：本轮处于 awaiting_approval 的
    # 累计时长——挂起中（approval pending）按 now−requested_at 活计算；已收口按
    # responded_at−requested_at；非门轮/零等待 None（键可省口径由 TurnDetail
    # serializer 承载，非零才携带）
    awaiting_ms: int | None = None
    approval_row = (
        await session.scalars(
            select(TurnApproval).where(TurnApproval.turn_id == turn_uuid)
        )
    ).first()
    if approval_row is not None and approval_row.requested_at is not None:
        end_at = approval_row.responded_at or datetime.now(UTC)
        awaiting_ms = max(
            0, int((end_at - approval_row.requested_at).total_seconds() * 1000)
        )
    # B22 approval 四形态投影（api.md §2.5 v1.37——非门轮键整体省略不置 null）：
    # pending=待裁决（verdict/expires_at/previews 全量——刷新恢复准源）；expired/
    # approved 行统一投影 "approved" + decided_by 区分（存储/投影命名分歧为契约
    # 自身定义：data-model §1.20 status 注 vs §2.5 decided 形态）；no_hit/shadow
    # 原样；canceled 行契约四形态未列——同按省略承载（anomalies 上报）
    approval_projection: dict[str, Any] | None = None
    # v1.39（REQ-073/A59 zone-OQ-07）：pure_kb 行（系统静默 pure 直答）不投影
    # approval 键——用户从未被问、无待裁决/裁决形态可投影（前端零改动）。
    if approval_row is not None and approval_row.status not in ("canceled", "pure_kb"):
        row_status = approval_row.status
        if row_status == "pending":
            approval_projection = {
                "status": "pending",
                "verdict": approval_row.verdict,
                "expires_at": approval_row.expires_at.isoformat(),
                "previews": approval_row.previews or [],
            }
            # G1 钉字（api.md §2.5 v1.72 travel pending 形态——本批评审钉字落地）：
            # trip_approval 门行增判别键 gate_kind + 冲突摘要三可选键（自行内
            # gate_payload 投影，键可省沿 §7.2 同键先例）；KB 门行 gate_payload
            # 缺省/无 kind 键 = 缺省形态逐字节不变。verdict 值域 travel 三值
            # budget|transport|conflict 由行值原样透传（open_approval :3140 实态）。
            gate_payload = approval_row.gate_payload
            if (
                isinstance(gate_payload, Mapping)
                and gate_payload.get("kind") == TRIP_GATE_KIND
            ):
                approval_projection["gate_kind"] = TRIP_GATE_KIND
                conflicts = gate_payload.get("conflicts")
                if isinstance(conflicts, list) and conflicts:
                    approval_projection["conflicts"] = conflicts
                if gate_payload.get("budget_overage") is not None:
                    approval_projection["budget_overage"] = gate_payload["budget_overage"]
                options = gate_payload.get("transport_options")
                if isinstance(options, list) and options:
                    approval_projection["transport_options"] = options
        elif row_status in ("approved", "expired"):
            approved_form: dict[str, Any] = {
                "status": "approved",
                "choice": approval_row.choice,
                "decided_by": approval_row.decided_by,
            }
            if approval_row.note is not None:
                approved_form["note"] = approval_row.note
            approval_projection = approved_form
        else:
            approval_projection = {
                "status": row_status,
                "verdict": approval_row.verdict,
            }
    # travel intake 两形态投影（api.md §2.5 :297-299 v1.66——非 intake 轮键整体省略
    # 不置 null；**与 approval 二键互斥回填**：intake 行在场即抑制 approval 投影
    # 〔同一轮至多一类挂起载体——载体互斥契约〕）：
    # - pending（轮 awaiting+载体=turn_intakes 行）：{status, brief, missing_fields,
    #   requested_at} + expires_at 仅偏好开启携带（行 expires_at 非 NULL——关闭缺省
    #   NULL 键省略沿 v1.12 先例，OQ-14）；
    # - 已收口：{status 四值, intent, brief, resolved_at}——canceled 行契约形态未列
    #   同按省略承载（镜像 approval canceled 省略口径）。
    intake_row_detail = (
        await session.scalars(
            select(TurnIntake).where(TurnIntake.turn_id == turn_uuid)
        )
    ).first()
    intake_projection: dict[str, Any] | None = None
    if intake_row_detail is not None:
        # 二键互斥（挂起载体语义——api.md §2.5「同一轮至多一类挂起载体：trip_approval
        # 门轮投影 approval、intake 门轮投影 intake」）：仅 intake 行 **pending**（轮
        # 当前挂起载体=intake）时抑制 approval 投影。已收口/审计行与 trip_approval
        # 门挂起并存合法（travel 双门链 §7.4——同一轮先 intake 后 trip_approval：
        # intake answered/passthrough 行留档 + trip 门 pending），此时 approval 挂起
        # 形态照常投影、intake 出已收口形态（评审 P1 载体互斥钉正——按行生命周期
        # 无条件抑制会把 trip 门轮的 approval 投影整体抹掉）
        if intake_row_detail.status == "pending":
            approval_projection = None
            intake_projection = {
                "status": "pending",
                "brief": _contract_intake_brief(intake_row_detail.brief),
                "missing_fields": intake_row_detail.missing_fields or [],
                "requested_at": (
                    intake_row_detail.requested_at.isoformat()
                    if intake_row_detail.requested_at
                    else None
                ),
            }
            if intake_row_detail.expires_at is not None:
                intake_projection["expires_at"] = intake_row_detail.expires_at.isoformat()
        else:
            # 已收口形态（api.md §2.5 v1.66 逐字——status 四值 answered|assisted|
            # passthrough|canceled 显式含 canceled：挂起中轮被取消收口的行同样投影
            # （resolved_at 由 _cancel_awaiting_turn 同事务落值）；intent 为解析留痕
            # OQ-10）
            intake_projection = {
                "status": intake_row_detail.status,
                "intent": intake_row_detail.intent,
                "brief": _contract_intake_brief(intake_row_detail.brief),
                "resolved_at": (
                    intake_row_detail.resolved_at.isoformat()
                    if intake_row_detail.resolved_at
                    else None
                ),
            }
    # M4 批次 3（REQ-025，api.md §2.5 v1.49 `attached_images` 四键投影）：按
    # position 升序（前端按数组序渲染；四键无 position）。**无图轮键整体省略**
    # （不置 null 不置空数组——响应逐字节不变）；T14 性能备注：每次详情多一次
    # turn_images SELECT（键省略判定需要），量级可接受本批不做优化（left join
    # 合并候选留档）。
    turn_image_rows = (
        await session.scalars(
            select(TurnImage)
            .where(TurnImage.turn_id == turn_uuid)
            .order_by(TurnImage.position.asc())
        )
    ).all()
    attached_images: list[AttachedImage] | None = None
    if turn_image_rows:
        attached_images = [
            AttachedImage(
                image_id=str(row.id),
                url=f"/api/v1/turns/{turn_id}/images/{row.id}",
                content_type=row.content_type,
                size_bytes=int(row.size_bytes),
            )
            for row in turn_image_rows
        ]
    # §2.5 vision 可选键（v1.49——自 turns.timing.vision 落库重建；无图轮/转写失败
    # 轮 timing 零键 → 本键省略；HITL 阶段 2 恢复/regenerate 读回轮同投影——源数据
    # turns.vision_note + turn_images 持久保留）
    turn_timing_raw = turn.timing if isinstance(turn.timing, dict) else {}
    vision_projection: dict[str, Any] | None = (
        dict(turn_timing_raw["vision"])
        if isinstance(turn_timing_raw.get("vision"), dict)
        else None
    )
    status = cast(TurnStatus, turn.status)
    mode = cast(SearchMode, turn.mode)
    timing = turn.timing if isinstance(turn.timing, dict) else {}
    stages_raw = timing.get("stages") or []
    usage = turn.usage if isinstance(turn.usage, dict) else {}
    images = _rebuild_images_briefs(image_event_row)
    # §2.5 stages[].thinking 重建源（v1.52/v1.54 增，B23/REQ-070）：thinking **聚合行**
    # （payload 含 stage_key+content）按 seq 升序；delta 帧不落库但防御过滤（仅收
    # content 非空行）。按 (stage_key, 段序) 一一对应——第 N 个该 key 的 stages 条目
    # ↔ 第 N 条同 key 聚合行（多段只在跨独立运行时出现：regenerate 多 write 段；
    # reflect 回路多次 LLM 调用合并单段，不产多段）
    thinking_event_rows = (
        await session.scalars(
            select(TurnEvent)
            .where(TurnEvent.turn_id == turn_uuid, TurnEvent.event_type == "thinking")
            .order_by(TurnEvent.seq.asc())
        )
    ).all()
    thinking_by_key: dict[str, list[str]] = {}
    for event_row in thinking_event_rows:
        payload = event_row.payload if isinstance(event_row.payload, dict) else {}
        key = payload.get("stage_key")
        content = payload.get("content")
        if isinstance(key, str) and isinstance(content, str) and content:
            thinking_by_key.setdefault(key, []).append(content)
    stage_items: list[StageBrief] = []
    thinking_ordinals: dict[str, int] = {}
    for entry in stages_raw:
        if not isinstance(entry, dict):
            continue
        entry_key = str(entry.get("stage_key", ""))
        ordinal = thinking_ordinals.get(entry_key, 0)
        thinking_ordinals[entry_key] = ordinal + 1
        segment_thoughts = thinking_by_key.get(entry_key) or []
        # label 缺则省略键（v1.52 钉正）：空串/非字符串一律 None（serializer 弹键）
        entry_label = entry.get("label")
        stage_items.append(
            StageBrief(
                stage_key=cast(StageKey, entry.get("stage_key", "")),
                status=cast(StageStatus, entry.get("status", "")),
                label=(
                    entry_label
                    if isinstance(entry_label, str) and entry_label
                    else None
                ),
                started_at=entry.get("started_at"),
                ended_at=entry.get("ended_at"),
                duration_ms=entry.get("duration_ms"),
                extra=entry.get("extra"),  # §7.2 extra 透传（§2.5 stages[].extra）
                # §7.2 stage 帧 detail 经 timing.stages 落库重建（§2.5 stages[].detail）
                detail=entry.get("detail") if isinstance(entry.get("detail"), str) else None,
                # §2.5 stages[].thinking：段序对应聚合行（余量忽略——无匹配段省略键）
                thinking=(
                    segment_thoughts[ordinal]
                    if ordinal < len(segment_thoughts)
                    else None
                ),
            )
        )
    return TurnDetail(
        turn_id=str(turn.id),
        thread_id=str(turn.thread_id),
        mode=mode,
        status=status,
        query=turn.query,
        query_lang=turn.query_lang,
        rewritten_queries=[str(q) for q in (turn.rewritten_queries or [])],
        parent_turn_id=str(turn.parent_turn_id) if turn.parent_turn_id else None,
        answer_md=turn.answer_md,
        sources=[
            SourceBrief(
                source_id=str(row.id),
                ref_no=int(row.ref_no),
                source_type=cast(SourceType, row.source_type),
                title=row.title,
                url=row.url,
                # 契约 snippet 必填；来源行为空（历史/异常行）按空串呈现
                snippet=row.snippet or "",
                # 契约 score 必填；来源缺分（异常行）按 0 分呈现
                score=float(row.score) if row.score is not None else 0.0,
                # M2（0012/m2_deep）起真实推导：深度已读原文行带 snapshot_id → true
                snapshot_available=row.snapshot_id is not None,
                # M3（0013 列 + B19 接线）起真实值：kb_doc_id 行列直投；
                # kb_chunk_id = kb_chunk_ids[0]（溯源下钻 §4.6 解析键——web 行 None）
                kb_doc_id=str(row.kb_doc_id) if row.kb_doc_id is not None else None,
                kb_chunk_id=(
                    str(row.kb_chunk_ids[0])
                    if isinstance(row.kb_chunk_ids, list) and row.kb_chunk_ids
                    else None
                ),
            )
            for row in source_rows
        ],
        images=images,  # §2.5 v1.12：自 turn_events images 行重建（键可省透传；零行→空数组）
        stages=stage_items,
        degraded=status == "degraded",
        degraded_reason=cast(DegradedReason | None, turn.degraded_reason),
        error=TurnError(**turn.error) if isinstance(turn.error, dict) else None,
        usage=UsageBrief(**usage),
        duration_ms=turn.duration_ms,
        export_available=mode == "deep"
        and bool(turn.answer_md)
        and status in ("completed", "degraded"),
        # REQ-036（api.md §2.5 v1.2 备查字段 / memory-api.md §0a 第 6 行）：无痕标志
        # 照常返回备查——前端 reconcile 以此恢复轮次级无痕提示条；getattr 防御式
        # 与门控三处（_apply_memory_injection/_consume_memory_directive/trace
        # metadata）同形——SimpleNamespace 假体面缺属性回落 False
        incognito=bool(getattr(turn, "incognito", False)),
        cancel_reason=cast(CancelReason | None, turn.cancel_reason),
        followups=(
            [str(item) for item in turn.followups]
            if isinstance(turn.followups, list)
            else None
        ),
        feedback_helpful=(
            bool(feedback_helpful) if feedback_helpful is not None else None
        ),
        created_at=turn.created_at,
        finished_at=turn.finished_at,
        awaiting_ms=awaiting_ms,
        approval=approval_projection,
        intake=intake_projection,
        errors=errors_projection,
        artifacts=artifacts_projection,
        attached_images=attached_images,
        vision=vision_projection,
        # M6 批次 6（§2.5 v1.1 / 0022 列）：记忆命中投影——'{}' 存量缺省归一空命中
        # 形态（恒非 None，恒在场——M6 起返回）
        memory_hits=_normalize_memory_hits(getattr(turn, "memory_hits", None)),
    )


def _normalize_memory_hits(raw: Any) -> dict[str, Any]:
    """turns.memory_hits → §2.5 投影形态（api.md §2.5 v1.1/v1.2）。

    - 列缺省 '{}'（存量轮/M5 之前）→ 归一空命中形态 {"profile_used": false, "items": []}
      （无痕轮写入侧同形态——api.md §2.5 逐字）；畸形值同路归一（防御）；
    - 正常形态：profile_used/items 直投；truncated 仅 true 时携带（键可省口径，
      与写入侧一致）。
    """
    if not isinstance(raw, dict) or not raw:
        return {"profile_used": False, "items": []}
    items = raw.get("items")
    out: dict[str, Any] = {
        "profile_used": bool(raw.get("profile_used")),
        "items": [item for item in items if isinstance(item, dict)] if isinstance(items, list) else [],
    }
    if raw.get("truncated") is True:
        out["truncated"] = True
    return out


async def ensure_turn_owner(
    session: AsyncSession, turn_id: str, *, user_id: str
) -> None:
    """建流前归属校验（api.md §7.1 515 行「turn_id 不存在 → 建流前 404001」）。

    与 get_turn_detail/cancel_turn 同口径：不存在/越权/非法 UUID 一律 404001
    「轮次不存在」（api.md §0 未找到与越权同码，不泄漏存在性）；SSE 端点在
    StreamingResponse 之前调用——错误经全局业务异常处理器出普通错误信封
    （application/json），而非流内错误帧。轻量存在性查询（select(Turn.id)，
    不加载整行与 sources）。
    """
    try:
        turn_uuid = uuid.UUID(turn_id)
        user_uuid = uuid.UUID(user_id)
    except ValueError as exc:
        raise NotFoundException(
            "轮次不存在", detail=f"非法 turn/user id：{turn_id!r}"
        ) from exc
    stmt = select(Turn.id).where(Turn.id == turn_uuid, Turn.user_id == user_uuid)
    if (await session.scalars(stmt)).first() is None:
        raise NotFoundException(
            "轮次不存在",
            detail=f"turn_id={turn_id} 不存在或不属于当前用户",
        )


async def seed_seq_from_db() -> None:
    """进程重启后按 turn_events 库内 max(seq) 逐线程种入 EventBus 计数器。

    不种入则新轮 seq 与持久化历史撞 uq(thread_id, seq)（event_bus.py docstring
    「生命周期」条）；lifespan 接线归接口任务（本函数零参可直接 await）。
    """
    stmt = select(TurnEvent.thread_id, func.max(TurnEvent.seq)).group_by(
        TurnEvent.thread_id
    )
    async with get_session_factory()() as session:
        rows = (await session.execute(stmt)).all()
    bus = get_event_bus()
    for thread_id, max_seq in rows:
        if max_seq is None:  # 无事件的线程：计数器保持零基线，跳过
            continue
        bus.seed_thread_seq(str(thread_id), int(max_seq))


# ---- 进程级持有者（main.py lifespan 启动时注册；路由层经此取）----

_thread_scheduler: ThreadScheduler | None = None


def _default_ask_continue_provider(user_id: str) -> Any:
    """「提问后继续」偏好供料缝生产装配（钉定书 §四.4 集成装配——B3 端点批接线，
    评审 P1 清偿）：返回 ``async (user_id) -> bool`` 闭包。懒 import
    PreferenceService 防装配期循环依赖（_default_activity_hook 同款先例）；短事务
    自持（调用即开短会话查询即关——偏好行读单键）；provider 内异常由
    ThreadScheduler._ask_continue_enabled 统一 fail-open 视同关闭。模块级函数
    （非嵌套）——集成测试直取断言默认装配缝（评审用例要求）。"""

    async def _resolve(user_id: str) -> bool:
        from app.services.preference_service import PreferenceService

        async with get_session_factory()() as session:
            return await PreferenceService(session).get_travel_intake_ask_continue(
                user_id
            )

    return _resolve(user_id)


def start_thread_scheduler(*, bus: EventBus | None = None) -> ThreadScheduler:
    """启动 ThreadScheduler 并注册进程级持有者（main.py lifespan 调用；B2 接线）。

    bus 缺省取 get_event_bus()（EventBus 先启——lifespan 顺序：EventBus →
    ThreadScheduler）；重复启动幂等返回既有实例。M6 批次 6：activity_hook 缺省挂
    get_extraction_runtime().note_activity（trigger A idle 计时——懒加载 import 防
    装配期循环依赖；runtime 未 start 时计时器照挂、idle fire 的 spawn 入队面
    自守卫）。
    """
    global _thread_scheduler
    if _thread_scheduler is None:

        def _default_activity_hook(thread_id: str) -> None:
            from app.services.memory_extraction_service import get_extraction_runtime

            get_extraction_runtime().note_activity(thread_id)

        _thread_scheduler = ThreadScheduler(
            bus=bus if bus is not None else get_event_bus(),
            checkpointer_provider=get_checkpointer,
            activity_hook=_default_activity_hook,
            ask_continue_provider=_default_ask_continue_provider,
        )
    return _thread_scheduler


def get_thread_scheduler() -> ThreadScheduler:
    """取进程级调度器（未启动时 fail-fast——组装层尚未 start 即消费属编程错误）。"""
    if _thread_scheduler is None:
        raise RuntimeError(
            "ThreadScheduler 尚未启动：请在 lifespan 启动钩子调用 start_thread_scheduler()"
        )
    return _thread_scheduler


def _file_gen_artifact_briefs(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """file_gen 登记行 dict → 契约 ArtifactBrief 五键投影（api.md §2.5/§7.2 v1.63：
    `{artifact_id, artifact_type:"file_gen", filename, content_type, size_bytes}`——
    size_bytes 归一 int（register 返回 str 形态）、rel_path/sandbox_path 不出事件面；
    畸形条目（非 Mapping/缺 artifact_id）防御跳过，不伪造不置 null）。"""
    return _artifact_briefs(rows, default_type="file_gen")


def _travel_artifact_briefs(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """travel trip 登记行 dict → 契约 ArtifactBrief 五键投影（批次 4——钉定书 §八③；
    artifact_type 取行值 "trip"（register 透传），其余口径与 file_gen 投影逐键一致）。"""
    return _artifact_briefs(rows, default_type="trip")


def _artifact_briefs(rows: list[dict[str, Any]], *, default_type: str) -> list[dict[str, Any]]:
    """登记行 dict → 契约 ArtifactBrief 五键投影（file_gen/travel 共用机械面——
    `{artifact_id, artifact_type, filename, content_type, size_bytes}`——size_bytes
    归一 int（register 返回 str 形态）、rel_path/sandbox_path 不出事件面；畸形条目
    （非 Mapping/缺 artifact_id）防御跳过，不伪造不置 null；artifact_type=行值优先、
    缺省回落 default_type）。"""
    briefs: list[dict[str, Any]] = []
    for item in rows:
        if not isinstance(item, Mapping):
            continue
        artifact_id = str(item.get("artifact_id") or "")
        if not artifact_id:
            continue
        try:
            size_bytes = int(item.get("size_bytes") or 0)
        except (TypeError, ValueError):
            size_bytes = 0
        briefs.append(
            {
                "artifact_id": artifact_id,
                "artifact_type": str(item.get("artifact_type") or default_type),
                "filename": str(item.get("filename") or ""),
                "content_type": str(item.get("content_type") or ""),
                "size_bytes": size_bytes,
            }
        )
    return briefs


@dataclass
class _RunContext:
    """单轮运行的内存聚合：stage 时间线配对、sources 计数（进程内，随轮消亡）。

    `spec_payload` / `mapping_payload`：运行开始时一次性捕获的资产快照 payload
    （OQ-11——轮内全部读取走该快照，热更仅对后续轮生效；ARCH §4.0/§6.1）。
    `mode`/`query`/`query_lang`：图外钩子（followups）判定与提示词装配的输入面
    （触发条件含 mode=fast；语言跟随 query_lang——与图内注入值同源）。
    """

    turn_id: str
    thread_id: str
    user_id: Any = None
    mode: str = "fast"
    query: str = ""
    query_lang: str = "en"
    spec_payload: Mapping[str, Any] = field(default_factory=dict)
    mapping_payload: Mapping[str, Any] = field(default_factory=dict)
    mcp_payload: Mapping[str, Any] = field(default_factory=dict)
    stages: list[dict[str, Any]] = field(default_factory=list)
    stage_started: dict[str, datetime] = field(default_factory=dict)
    stage_label: dict[str, str] = field(default_factory=dict)
    # B23/REQ-070（api.md §7.1/§7.2 v1.52）思考链聚合面：
    # - `thinking_buffers`：stage_key → 当前阶段段思考文本片段（stage 帧 running→done/failed
    #   窗口内累积；messages 流 delta 与节点内 custom thinking 同通道入同一缓冲）；
    # - `thinking_buffer_chars`：stage_key → 已缓冲字符数（长度帽增量计数，F1）；
    # - `thinking_truncated`：stage_key → 是否已触 64 KiB 帽（聚合帧 `truncated` 标记源）；
    # - `thinking_segments`：已收口阶段段 `{stage_key, content[, truncated]}`（段序=stages
    #   条目创建序，与 §2.5 `(stage_key, 段序)` 一一对应）；轮终态收口时逐条 flush 聚合帧。
    thinking_buffers: dict[str, list[str]] = field(default_factory=dict)
    thinking_buffer_chars: dict[str, int] = field(default_factory=dict)
    thinking_truncated: dict[str, bool] = field(default_factory=dict)
    thinking_segments: list[dict[str, Any]] = field(default_factory=list)
    sources_count: int = 0
    # regenerate 微图（api.md §2.12 v1.19）：True = 只重跑 synthesis——终态落库走
    # stages 追加/duration_ms 不覆写/成功后清 error+degraded_reason（决策 14）；
    # fused/search_strategy 为重建输入（不重检索；synthesis 变体选择与 followups 来源面）
    regenerate: bool = False
    # HITL 手动重选（api.md §2.1 v1.46）：本轮 override 捕获值（_execute_turn 从
    # scheduler._hitl_overrides pop 后暂存——initial_state 注入源 + 2.5 留痕补写
    # _merge_override_hitl_extra 消费源；None=非 override 轮 G3）
    hitl_override: dict[str, str | None] | None = None
    fused: list[dict[str, Any]] = field(default_factory=list)
    # deep regenerate 输入（api.md §2.12 v1.28）：collected_sources=ref_no 账本重建
    # （writer 来源块 [n]=ref_no、finalize 引用核对账本）；fast 分支零消费恒空
    collected_sources: list[dict[str, Any]] = field(default_factory=list)
    search_strategy: str = "web"
    # B22 两阶段（api.md §2.5 v1.37 awaiting_ms/duration_ms 扣除口径）：阶段 2 恢复
    # 时由 resume_turn 按 approval 行 requested_at→responded_at 计算注入——终态落库
    # duration=wall−awaiting（等待段不入系统时长，hitl-OQ-03）
    awaiting_ms: int = 0
    # B22 阶段 2 恢复标记：终态 timing.stages 走 merge（保留阶段 1 段〔rewrite+
    # extra.hitl 判定帧〕追加阶段 2 段——回看时间线与非门轮 [rewrite,search,write]
    # 一致；评审 medium#4(b)），duration 正常覆写（净值，awaiting_ms 扣除）
    resumed: bool = False
    # 轮级 usage 累计（M2 批次 1 方案 A——docs/m2-usage-probe-batch0.md §3/§4）：
    # UsageCollector 随 build_turn_callbacks 并列注入 astream callbacks（fast/deep
    # 通用；随 RunnableConfig 继承传播，deepagents 子代理调用同面覆盖），
    # _finish_completed 消费 total() 填 done.usage 与 turns.usage。
    usage_collector: Any = None
    # decision 分歧样本采集（data-model §1.21 v1.26 / 方案 §3.1）：`rewrite_shadow_extra`
    # 暂存所选 rewrite done 帧的 **extra 整体**（含 `decision_shadow` 观测子字典 +
    # 可能的 `fallback` 键——light 兜底排除的判据面）；`rewrite_shadow_done_count`
    # 记本轮 shadow done 帧数（1=常规、2=B19 纠错第二趟，取末帧与 final_state 配对；
    # 纯内存零 IO，仅 fast 轮非空）。`history` 暂存轮发起时装配的 `[{q, a_head}]`
    # 形态（= decision `build_state_text` 输入源；final_state 不含 history，故在
    # _execute_turn 装配处快照，供采集器原样入库——回放同形）。
    rewrite_shadow_extra: dict[str, Any] | None = None
    rewrite_shadow_done_count: int = 0
    history: list[dict[str, str]] = field(default_factory=list)
    # M4 批次 3（REQ-025）：附图转写观测与载体面——
    # - `vision_extra`：stage(rewrite|plan, done) 帧 extra.vision 载体（三键
    #   {image_count,note_chars,ms}——api.md §2.5 v1.49 逐字；存在才并入，恢复轮
    #   不发 plan done 帧改走 F3 diagnostics 载体）；
    # - `vision_timing`：turns.timing.vision 载体（同三键——awaiting 挂起快照与
    #   终态落库共用；失败/disabled/过滤命中轮恒 None=零键）；
    # - `vision_diagnostics`：runner 层 vision 诊断累积（契约三码 vision_failed/
    #   vision_disabled/vision_note_blocked，stage=vision——done.diagnostics 载体
    #   合流源，非封闭枚举）；
    # - `vision_note`：regenerate 读回通道（_build_regenerate_context 自 turn 行
    #   成品块读入 → 微图 state 注入；主路径不经本字段——前置步骤直注入 initial_state）。
    vision_extra: dict[str, Any] | None = None
    vision_timing: dict[str, Any] | None = None
    vision_diagnostics: list[dict[str, Any]] = field(default_factory=list)
    vision_note: str = ""
    # M5 批次 2b 显式记忆面（memory-api.md §3.1/§5.1）：
    # - `memory_saved`：本轮 save_explicit 写入成功计数（done.memory_saved 投影源，
    #   仅 >0 时出现——§5.1 逐字）；
    # - `memory_pii_rejected`：显式指令命中 PII 门硬拦（done.memory_pii_rejected
    #   投影源——api.md v1.32 可选 boolean 恒 true 仅拦截轮出现）；
    # - `memory_diagnostics`：runner 层 PII 拦截诊断累积（{stage, reason:pii_rejected}
    #   图内诊断形态——done.diagnostics 合流源，非 API 面，零 payload）。
    memory_saved: int = 0
    memory_pii_rejected: bool = False
    memory_diagnostics: list[dict[str, Any]] = field(default_factory=list)
    # M5 盘点全量注入（memory-api.md §2 v1.13 / ARCH v1.118）：
    # - `memory_inventory`：图前候选期 pack.inventory（门 1 命中且 enabled 构造成功）
    #   ——stage(rewrite,done).extra.strategy=recall 时改写 turns.memory_hits 的载荷源；
    #   无候选/构造失败/功能关=None（常规路径逐字节）。
    # - `memory_inventory_rewritten`：本轮已改写幂等哨兵（B19 纠错第二趟可能再发
    #   rewrite done——只改写一次/不重复 usage 回写）。
    memory_inventory: InventoryPack | None = None
    memory_inventory_rewritten: bool = False
    # 常规 pack 已命中 memory_id 集（盘点列改写时补回写口径：交集条目已由
    # _emit_memory_hit_event 回写过，不得重复 +usage_count）
    memory_regular_hit_ids: set[str] = field(default_factory=set)
    # REQ-071：rerank 分内部信号暂存（fuse_rerank emit_rerank_scores → 紧随的 sources
    # 批次消费后清空）——分值与 batch 条目 index 对位，仅落库 sources.rerank_score
    # （sources 事件 payload 零字段变更）。
    pending_rerank_scores: list[Any] | None = None
    # M7 批次 2（REQ-075/OQ-59）file_gen 聚合面——聚合惯例选型=**顶层 updates 帧旁路
    # 捕获**（memory_directive 消费先例同款：fast/deep 子图节点返回 dict 经 MainState
    # 同名投影回填、顶层 updates 帧携带；custom 帧无此信号面——file_gen 节点产物走
    # state 返回不走 custom）：
    # - `file_gen_artifacts`：file_gen 节点产物登记行 dict 列表（register 返回形态，
    #   size_bytes 为 str）——done.artifacts 投影源（_file_gen_artifact_briefs 五键
    #   归一）；fallback/degraded/canceled 三个 done 构造点不消费（失败/取消轮零产物）；
    # - `file_gen_intent`：rewrite `needs_file_gen` 意图信号（M7 批次 3 起 rewrite
    #   产出——fast_rewrite `_apply_file_gen_signal` 落 state，needs=false 零键）——
    #   followups 抑制判定源（should_generate_followups 第五参，判定基于意图 REQ-076）；
    # - `timeout_handle`：asyncio.timeout 句柄（进入 context 时 as tm 暂存）——
    #   _translate_custom 消费 stage(file_gen, running) 帧时 reschedule 包络
    #   （PRD OQ-61 轮包络=正文包络+turn_extra_timeout_s；绝对时刻语义）。
    file_gen_artifacts: list[dict[str, Any]] = field(default_factory=list)
    file_gen_intent: bool = False
    timeout_handle: Any = None
    # travel 批次 4（钉定书 §八③——file_gen 同款惯例）：travel_writer trip 登记行
    # （顶层 updates 帧旁路捕获）→ done.artifacts 投影源（_travel_artifact_briefs）
    travel_artifacts: list[dict[str, Any]] = field(default_factory=list)


# ---- sources 限长 varchar 列截断护栏（D2-01，探针实证缺陷修复 2026-11-21）----
#: 列宽事实源 = data-model.md §1.5 DDL 契约（零 DDL 口径的落库前防线）：
#: source_type varchar(8)、title varchar(512)；url/snippet 为 Text 无列宽、
#: score 为 numeric——不在 varchar 截断面。PG varchar(n) 计字符不计量，
#: 与 Python len(str) 同口径。
_SOURCE_TYPE_MAX_LEN = 8
_SOURCE_TITLE_MAX_LEN = 512


def _decimal_or_none(value: Any) -> Decimal | None:
    """数值 → Decimal（numeric 列）；None/布尔/非数值 → None（无分不伪造）。

    REQ-071：sources.rerank_score 落库面（data-model §1.5 v1.32——rerank 未跑/失败
    兜底/单条无分=null）；score 列既有转换口径不变。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return Decimal(str(value))


def _clamp_source_item(item: Mapping[str, Any], *, face: str) -> dict[str, Any]:
    """sources 行来源卡限长 varchar 列截断护栏（单点收口——TurnRunner 全部
    sources 行构造面都经此函数）。

    缺陷（探针 D2-01，docs/perf-sampling-m2.md）：英文长标题来源（>512 字符，
    探针轮 ref_no=34）直落 sources 表 → asyncpg StringDataRightTruncationError
    → 组装段 INSERT 崩溃 → 轮兜底 degraded(500001)（33 来源已集、thinking/token
    零产出）。修复口径（2026-11-21 用户裁决：当批即修·截断护栏形态，零迁移零
    契约升版）：
    - **截断不丢行**——引用编号稳定性优先（[n]↔ref_no 一一对应与
      done.source_count 零变化），超宽值按列宽取前缀；
    - **覆盖全部限长 varchar 列**（source_type+title，非仅 title）；
    - **返回拷贝**（不改图侧入参 dict，同 source_id 回写「拷贝重写」纪律），
      SSE batch / turn_events payload / sources 行三面同源截断（可对账）；
    - 截断留痕走 AgentLog warning（现场既有观测口径）：只记面名/列名/原长/
      截后长，零内容回显（B15 同款——被截内容可能含外部标题原文，日志面防
      二次泄漏）。
    """
    out = dict(item)
    for column, max_len in (
        ("source_type", _SOURCE_TYPE_MAX_LEN),
        ("title", _SOURCE_TITLE_MAX_LEN),
    ):
        value = out.get(column)
        if not isinstance(value, str) or len(value) <= max_len:
            continue
        out[column] = value[:max_len]
        AgentLog(
            message=(
                f"sources 限长列截断落库：face={face} column={column} "
                f"original_len={len(value)} clamped_len={max_len}"
            ),
            graph="turn_runner",
        ).warning()
    return out


def _rebuild_collected_source(index: int, row: Any) -> dict[str, Any]:
    """regenerate 账本条目重建（deep 分支 collected_sources）：sources 行 → 候选 dict。

    修复 2（B19 回归同根因第二断点）：KB 行（source_type="kb"、url=None，写入侧已落
    kb_doc_id/kb_chunk_ids 两列）补带 `origin="kb"`/`kb_doc_id`/`chunk_id`
    （chunk_id=kb_chunk_ids[0]）——否则 writer 来源块会把 KB 卡渲染成 source="" 的
    web 卡（`_sources_block` 按 origin 判 KB）。web 行条目形态逐字节不变（纯 web
    regenerate 输入零变化）。
    """
    source_type = str(row.source_type or "web")
    item: dict[str, Any] = {
        "ref_no": int(row.ref_no) if row.ref_no is not None else index,
        "url": row.url,
        "title": row.title,
        "snippet": row.snippet or "",
        "source_type": source_type,
        "score": float(row.score) if row.score is not None else 0.0,
    }
    if source_type == "kb":
        chunk_ids = getattr(row, "kb_chunk_ids", None)
        kb_doc_id = getattr(row, "kb_doc_id", None)
        item["origin"] = "kb"
        item["kb_doc_id"] = str(kb_doc_id) if kb_doc_id else None
        item["chunk_id"] = (
            str(chunk_ids[0]) if isinstance(chunk_ids, list) and chunk_ids else None
        )
    return item


# ---- turns.query_type 落库值域（0015 迁移 / data-model §1.3 v1.24）----
#: 八值枚举唯一事实源=app.agent.state.QueryType（与节点 fast_rewrite.QueryType
#: 双源锁死）；本集合只做落库前比对，不从字面重复枚举。
_QUERY_TYPE_VALUES: frozenset[str] = frozenset(get_args(QueryType))


def _query_type_or_none(value: Any) -> str | None:
    """turns.query_type 落库值：契约八值原样，其它值/非 str 一律 None。

    **不写 "other" 兜底**（v1.24：无效即 null——避免把未知形态伪装成合法题型
    污染标定分组）；rewrite 前失败轮无该键自然落 null。
    """
    return value if isinstance(value, str) and value in _QUERY_TYPE_VALUES else None


class ThreadScheduler:
    """同线程并发四策略调度 + TurnRunner 图执行管线（进程内单例，短事务自持）。

    依赖全部构造注入（bus/session_factory/graph/快照）——单测零网络假体直构；
    生产由 start_thread_scheduler() 缺省装配（EventBus/db session factory/桩主图
    单例/Nacos 快照消费）。线程串行发布 + 单事件循环——进程内状态（取消标志/
    唤醒事件）无跨任务竞争。
    """

    def __init__(
        self,
        *,
        bus: EventBus,
        session_factory: Any = None,
        graph: Any = None,
        spec_snapshot: AssetSnapshot | None = None,
        mapping_snapshot: AssetSnapshot | None = None,
        tools_registry: ToolRegistry | None = None,
        regenerate_graph_override: Any = None,
        deep_regenerate_graph_override: Any = None,
        checkpointer_provider: Any = None,
        memory_service_factory: Any = None,
        activity_hook: Any = None,
        ask_continue_provider: Any = None,
    ) -> None:
        self._bus = bus
        self._session_factory = (
            session_factory if session_factory is not None else get_session_factory()
        )
        self._graph: Any = graph if graph is not None else main_graph
        # ADR-M3（批次 2a）：checkpointer 懒加载单例 provider（async callable→
        # AsyncPostgresSaver）。**挂图编译的 langgraph 运行时等价通道 = astream
        # configurable 注入 CONFIG_KEY_CHECKPOINTER（"__pregel_checkpointer"——
        # langgraph 借出通道常量，根图 loop 与子图 task patch 同键消费）**；批次 0
        # 探针 + 本批 MemorySaver 行为探针实证：子图编译期挂 saver 在主壳嵌套调用下
        # 被 config patch 覆盖为 no-op、零持久化，根图 configurable 注入才是跨轮持久
        # 通路。单测 None=不注入（无 checkpointer 面，图行为与现状逐字节）；生产由
        # start_thread_scheduler 装配 get_checkpointer。
        self._checkpointer_provider = checkpointer_provider
        # M5 批次 2b 显式记忆装配（memory-api.md §3.1）：零参 callable → async 上下文
        # 管理器 → MemoryService（store 单例 + 短事务 session——TurnRunner 例外先例：
        # 退出时 commit）。None=缺省生产装配（`_default_memory_service_factory`）；
        # 单测注入假体（零 store/零 DB 依赖）。
        self._memory_service_factory = memory_service_factory
        # M6 批次 6（trigger A，§3.3）：线程活动钩子（done/取消/新轮排队等
        # _nudge_thread 触点全部视作「会话活动」信号）——重置该线程 idle 计时器
        # （无痕轮 done 同样参与 idle 计时：无痕只豁免记忆不豁免会话活动语义）。
        # None=缺省生产装配 get_extraction_runtime().note_activity；单测注入假体/
        # None 跳过（零 runtime 依赖）。
        self._activity_hook = activity_hook
        # regenerate 微图（api.md §2.12 / 决策 10）：None = 用模块级单例（import 一次
        # 编译一次）；单测/联装可注入假体。deep 分支同构注入面（§2.12 v1.28）
        self._regenerate_graph = regenerate_graph_override
        self._deep_regenerate_graph = deep_regenerate_graph_override
        self._spec_snapshot = spec_snapshot
        self._mapping_snapshot = mapping_snapshot
        self._tools_registry = tools_registry
        # 进程内取消标志：turn_id → cancel_reason（user|superseded|rolled_back）；
        # 图循环在每个事件边界 pop 感知（B2 桩图节点间即边界；B3 guards 同语义实装）
        self._cancel_flags: dict[str, str] = {}
        # 挂起开行遇既有已裁决审批行的续跑防重入集合（幂等防线——open_approval
        # 上抛 _ApprovalGateAlreadyResolvedError 后按既有裁决重进阶段 2；同 turn
        # 重入第二次即停手判不变式破坏，防死循环）
        self._gate_redispatch_guards: set[str] = set()
        # 线程级变更信号：run_turn 终态/取消/出队时 set，等待者即时唤醒
        # （DB 是启动条件的事实源，event 仅延迟优化——clear 竞态无害，有 0.2s 兜底轮询）
        self._thread_events: dict[str, asyncio.Event] = {}
        # 线程级抢占标记：thread_id → 抢占轮 turn_id（interrupt/rollback 新轮）。
        # 裁决 A（2026-11-08，api.md §0 打断时序「立即=不经排队」的唯一自洽读法）：
        # 「有 running 且有 queued」时打断 running 后执行槽归新轮（插队、不经排队），
        # 既有 queued 轮顺延到新轮终态之后（保持 queued，自动启动触发点后移）。
        # 清除点三处（任何路径都不留无终态清除点的永久标记，评审 P2）：
        # ① _persist_terminal 抢占轮终态；② schedule_turn 读不到行/行已终态；
        # ③ _can_start 消费时自愈（被引用轮已消失或已终态 → 失配即清）。
        # 登记在 resolve 内（请求事务未提交），事务回滚时行消失但进程内标记已在
        # ——②③ 即该场景的兜底；进程重启后标记随进程消亡（BackgroundTask 不复跑、
        # 孤儿清理兜底）。
        self._preempt_turns: dict[str, str] = {}
        # B22 awaiting 打断收口的 SSE 延发队列（评审 high#1）：interrupt/rollback
        # 对 awaiting 轮在请求事务内直接落库收尾（先于 commit）——SSE 两帧
        # （approval_resolved(resolved_by=conflict)+done(canceled)）必须提交后发布
        # （「先落库后发布」不变式），故入队挂起、schedule_turn 入口（BackgroundTask
        # =POST 响应后=事务已提交）flush；条目 {turn_id, thread_id, reason, duration_ms}
        self._deferred_awaiting_sse: list[dict[str, Any]] = []
        # HITL 手动重选进程内捕获（api.md §2.1 v1.46——on_conflict 同款零 DDL）：
        # turn_id → {"scope": kb_only|web_only|both, "reselect_of": 源轮 id|None}。
        # 登记在 resolve_conflict_on_submit（请求事务内，POST /threads 与追问端点
        # 透传），消费在 _execute_turn initial_state 构建（pop 一次性）；执行面不落
        # 库——服务重启丢排队轮的 override，该轮回落现状 hybrid（api.md §2.1 v1.46
        # 字段行如实钉注）。override 轮门判定被跳过、无 turn_approvals 行，
        # 与 B22 审批面结构性互斥。
        self._hitl_overrides: dict[str, dict[str, str | None]] = {}
        # travel 批次 5「提问后继续」偏好供料缝（钉定书 §四.4 注入缝——挂起路径
        # open_intake expires_at 写入判据/collect intake 臂收口判据消费）：provider
        # 签名 ``async (user_id) -> bool``；缺省 None→False（关闭态=一直挂起=现状
        # 语义，fail-open 与 G3 同向）；集成装配（provider 接 PreferenceService）
        # 随 B3 端点批接线。查询异常视同关闭（fail-open 不阻塞挂起）。
        self._ask_continue_provider = ask_continue_provider
        # travel regenerate D1 组合判据种子（钉定书附 D1 建议钉法——进程内捕获，
        # _hitl_overrides 同款先例：服务重启丢 → 回落全量重规划 fail-safe）：
        # turn_id ∈ seeds=「regenerate 提交时 status='failed' ∧ 域卡在档」→ 重规划
        # 注入域卡只重派缺失域；completed/degraded 的 regenerate=四域全量重跑不注入
        # （登记在 regenerate_turn 请求事务后、消费在 _execute_turn travel_replan）。
        self._travel_replan_failed_seeds: set[str] = set()

    # ---- 抢占标记维护（裁决 A：清除点见 _preempt_turns 注释）----

    async def _flush_deferred_awaiting_sse(self) -> None:
        """awaiting 打断收口的 SSE 延发 flush（评审 high#1）：逐条发布
        approval_resolved(resolved_by=conflict，无 choice 键)+done(finish=canceled,
        cancel_reason=reason)——单条失败不中断队列（下条继续；失败留 WARN）。
        队列为进程内存（重启即丢）：重启后打断轮已 canceled 终态、订阅者经 2.5
        对账收敛（与既有「进程重启孤儿清理」同级兜底）。

        幽灵帧防护（评审遗留①批次 5 清偿）：入队在请求事务内、本 flush 在提交后
        窗口——两者之间事务可能整体回滚（行回 awaiting_approval）。发布前对 DB
        真值复核：非 canceled 行的队列项丢弃（队列清理、零发布、WARN 留痕），
        订阅者不被「幽灵 canceled 帧」误导（轮实际仍在等待审批）。"""
        while self._deferred_awaiting_sse:
            item = self._deferred_awaiting_sse.pop(0)
            try:
                async with self._session_factory() as session:
                    row_status = await session.scalar(
                        select(Turn.status).where(
                            Turn.id == uuid.UUID(item["turn_id"])
                        )
                    )
            except Exception as exc:  # noqa: BLE001 —— 复核失败=丢弃不发布（宁可
                # 漏帧走 2.5 对账，不发未经提交证实的 canceled 帧）
                AgentLog(
                    message=(
                        f"awaiting 延发队列行状态复核失败（丢弃不发布）："
                        f"turn={item['turn_id']} {type(exc).__name__}"
                    ),
                    graph="turn_runner",
                ).warning()
                continue
            if row_status != "canceled":
                AgentLog(
                    message=(
                        "awaiting 延发队列幽灵帧丢弃（行非 canceled——入队后事务"
                        f"回滚）：turn={item['turn_id']} 行状态={row_status}"
                    ),
                    graph="turn_runner",
                ).warning()
                continue
            ctx_like = _RunContext(
                turn_id=item["turn_id"], thread_id=item["thread_id"]
            )
            try:
                await self._publish_and_persist(
                    ctx_like,
                    "approval_resolved",
                    {"decided_by": "system", "resolved_by": "conflict"},
                )
                await self._publish_and_persist(
                    ctx_like,
                    "done",
                    {
                        "finish": "canceled",
                        "degraded": False,
                        "degraded_reason": None,
                        "duration_ms": item["duration_ms"],
                        "source_count": 0,
                        "usage": {},
                        "cancel_reason": item["reason"],
                    },
                )
            except Exception as exc:  # noqa: BLE001 —— 单条失败不阻塞队列
                AgentLog(
                    message=(
                        f"awaiting 打断 SSE 延发失败（订阅者经 2.5 对账）："
                        f"turn={item['turn_id']} {type(exc).__name__}"
                    ),
                    graph="turn_runner",
                ).warning()

    def _forget_preempt(self, thread_id: str, turn_id: str) -> None:
        """清除指向 turn_id 的线程级抢占标记（幂等；失配不动——已被新登记覆盖）。

        终态收尾（_persist_terminal）与消费时自愈（_can_start）共用：只要标记
        指向的轮不再是「本线程的未终态抢占轮」，标记即无继续生效的理由。
        """
        if self._preempt_turns.get(thread_id) == turn_id:
            self._preempt_turns.pop(thread_id, None)

    def _forget_preempt_turn(self, turn_id: str) -> None:
        """按轮 id 清除抢占标记（行已不存在时拿不到 thread_id——表极小，线性扫描）。"""
        for thread_id in [
            tid for tid, preemptor in self._preempt_turns.items() if preemptor == turn_id
        ]:
            self._preempt_turns.pop(thread_id, None)

    @staticmethod
    def _preemptor_alive(preemptor: str, rows: Sequence[Any]) -> bool:
        """抢占标记有效性：被引用轮仍在场且未终态（pending/running/queued）。

        被引用轮不存在（登记后请求事务回滚）/已终态 → 失配，标记应自愈清除；
        status 判据而非「出现在查询结果里」（终态行不构成启动阻塞）。
        """
        return any(
            str(other.id) == preemptor
            and other.status in (*ACTIVE_STATUSES, QUEUED_STATUS)
            for other in rows
        )

    # ---- 轮快照（OQ-11：运行周期开始时一次性捕获 AssetSnapshot，轮内全部读取走该快照）----

    def _capture_spec_payload(self) -> Mapping[str, Any]:
        """一次性捕获 Agent Spec 快照 payload（OQ-11）——调用方每运行周期至多一次。"""
        snap = self._spec_snapshot
        if snap is None:
            snap = get_asset_center().snapshot(_SPEC_DATA_ID)
        if snap is None:
            raise RuntimeError(f"Agent Spec 快照不可用（{_SPEC_DATA_ID} 未装载）")
        return snap.payload

    def _capture_mapping_payload(self) -> Mapping[str, Any]:
        """一次性捕获模型映射快照 payload（OQ-11）——调用方每运行周期至多一次。"""
        snap = self._mapping_snapshot
        if snap is None:
            snap = get_asset_center().snapshot(_MAPPING_DATA_ID)
        if snap is None:
            raise RuntimeError(f"模型映射快照不可用（{_MAPPING_DATA_ID} 未装载）")
        return snap.payload

    def _capture_mcp_payload(self) -> Mapping[str, Any]:
        """一次性捕获 MCP 清单快照 payload（OQ-11 同源——搜索链解析的配置面）。

        资产中心未启动（单测/Studio 直跑）→ 空表（链解析回落全不可用——假体注入面）。
        """
        try:
            snap = get_asset_center().snapshot(_MCP_DATA_ID)
        except Exception as exc:  # noqa: BLE001 —— 回落属预期运行形态（组装层未启动）
            AgentLog(
                message=f"mcp 快照捕获异常（回落空表）：{type(exc).__name__}: {exc}",
                graph="turn_runner",
            ).warning()
            return {}
        if snap is None:
            AgentLog(
                message="mcp 快照缺失（store 无该 dataId）",
                graph="turn_runner",
            ).warning()
            return {}
        if not snap.payload:
            AgentLog(
                message=(
                    f"mcp 快照为空 payload（version={snap.version} md5={snap.md5} "
                    f"data_id={snap.data_id} updated_at={snap.updated_at}）"
                ),
                graph="turn_runner",
            ).warning()
        return snap.payload

    def _default_policy(self, spec_payload: Mapping[str, Any]) -> str:
        """缺省并发策略（入参=已捕获快照，不再实时读）。"""
        turn = spec_payload.get("turn") or {}
        return str(turn.get("default_on_conflict", _DEFAULT_POLICY))

    def _turn_timeout_s(self, spec_payload: Mapping[str, Any], mode: str) -> float:
        """轮级硬超时（入参=已捕获快照，不再实时读；500301 熔断依据）。

        分档内置兜底：fast 120 / deep 600（nacos-config §3 v1.40）；mode 未知回落 fast。
        """
        spec = spec_payload.get(mode) or {}
        default = _DEFAULT_TURN_TIMEOUT_S.get(mode, _DEFAULT_TURN_TIMEOUT_S["fast"])
        return float(spec.get("turn_timeout_s", default))

    # ---- 提交裁决（请求事务内；路由层在建轮后、响应前调用）----

    async def resolve_conflict_on_submit(
        self,
        session: Any,
        *,
        thread_id: str,
        turn_id: str,
        on_conflict: str | None,
        hitl_scope_override: str | None = None,
        hitl_reselect_of: str | None = None,
    ) -> SubmitDecision:
        """并发策略裁决 + 状态推进 + 打断登记（请求级 session，事务边界归 get_db）。

        - 决策矩阵产出 proceed/enqueue/interrupt/rollback；REJECT 抛 409001
          （ConflictException——请求级 get_db 整体回滚，thread_service 刚建的
          pending turn 行随之消除，零残留）；
        - 状态推进：proceed → running（POST 响应 status=running，api.md §2.1）、
          enqueue/interrupt/rollback → queued（响应 status=queued）；
        - interrupt/rollback 对每个 ACTIVE 轮登记协作式取消标志（superseded/
          rolled_back）——被打断轮由图循环节点边界感知后收尾；新轮登记为线程级
          抢占轮（裁决 A：被打断轮终态后插队启动，既有 queued 顺延）。
          抢占登记在本请求事务内（进程内存，先于 commit）——若事务其后回滚
          （新轮行消失），标记由消费侧自愈清除（_can_start 校验失配 /
          schedule_turn 读不到行），不会永久阻塞该线程既有 queued 轮（评审 P2）；
        - **HITL 手动重选捕获（api.md §2.1 v1.46）**：`hitl_scope_override` 显式
          携带时登记进程内捕获（`_hitl_overrides`，on_conflict 同款零 DDL 不落库
          ——消费面 _execute_turn initial_state 注入）；`hitl_reselect_of` 仅与
          scope 同发合法（DTO validator 已拦，此处防御性透传）。缺省缺键零登记
          （G3——存量轮零行为变化）。
        """
        # OQ-11：请求周期一次性捕获 spec 快照为执行依据（缺省策略读快照，不实时反复读；
        # 热更仅对新提交生效——api.md §0 / nacos-config.md §3 turn 节生效边界）
        spec_payload = self._capture_spec_payload()
        policy = on_conflict if on_conflict is not None else self._default_policy(spec_payload)
        # 裁决串行化（评审 P2）：先 FOR UPDATE 锁线程行再查活动轮——READ COMMITTED
        # 下两个并发 POST 互相看不到对方未提交轮，双双 PROCEED 会击穿「每线程同时
        # 一轮」；线程行锁把两笔裁决串成先后事务，后者读到前者已提交的 running。
        await session.execute(
            select(Thread).where(Thread.id == uuid.UUID(thread_id)).with_for_update()
        )
        stmt = select(Turn).where(
            Turn.thread_id == uuid.UUID(thread_id),
            Turn.id != uuid.UUID(turn_id),
            # B22 awaiting 计入占线集（api.md §2.5 awaiting 语义①——同线程单
            # in-flight 不变式；409001 未终态判定集含 awaiting）
            Turn.status.in_([*ACTIVE_STATUSES, QUEUED_STATUS, AWAITING_APPROVAL_STATUS]),
        )
        rows = (await session.scalars(stmt)).all()
        has_running = any(
            row.status in ACTIVE_STATUSES or row.status == AWAITING_APPROVAL_STATUS
            for row in rows
        )
        has_queued = any(row.status == QUEUED_STATUS for row in rows)
        decision = decide_on_submit(policy, has_running=has_running, has_queued=has_queued)
        if decision is SubmitDecision.REJECT:
            raise ConflictException(
                "线程已有进行中轮次",
                detail=(
                    f"thread {thread_id} policy={policy} "
                    f"has_running={has_running} has_queued={has_queued}"
                ),
            )
        me = await session.get(Turn, uuid.UUID(turn_id))
        if me is not None:
            if hitl_scope_override is not None:
                # v1.46 override 捕获（与状态推进同事务窗口——随 BackgroundTask/
                # 排队晋升被 _execute_turn 一次性 pop 消费；进程重启即丢，回落现状）
                self._hitl_overrides[turn_id] = {
                    "scope": str(hitl_scope_override),
                    "reselect_of": str(hitl_reselect_of) if hitl_reselect_of else None,
                }
            if decision is SubmitDecision.PROCEED:
                me.status = "running"
                # started_at=图运行开始（data-model.md §1.3）：PROCEED 不经
                # _promote_running，同事务盖章——否则即时轮 started_at 落到
                # 终态防御分支≈finished_at（评审 P2）
                me.started_at = datetime.now(UTC)
            else:
                me.status = QUEUED_STATUS
        if decision in (SubmitDecision.INTERRUPT, SubmitDecision.ROLLBACK):
            reason = "superseded" if decision is SubmitDecision.INTERRUPT else "rolled_back"
            for row in rows:
                if row.status in ACTIVE_STATUSES:
                    self._cancel_flags[str(row.id)] = reason
                elif row.status == AWAITING_APPROVAL_STATUS:
                    # B22 awaiting 打断=无协程直接收尾（api.md §0 v1.37——interrupt/
                    # rollback 对 awaiting 轮直接落库收尾非等标志）：请求事务内落
                    # canceled（随 get_db commit）+ 审批行 canceled（helper 同事务）；
                    # SSE 两帧（approval_resolved(resolved_by=conflict)+done
                    # (canceled)）入延发队列——schedule_turn 入口（POST 响应后=
                    # 事务已提交）flush，守「先落库后发布」不变式（评审 high#1）
                    row.status = "canceled"
                    row.cancel_reason = reason
                    row.finished_at = datetime.now(UTC)
                    duration_ms = await self._finalize_cancelled_approval_row(
                        session, row.id
                    )
                    self._deferred_awaiting_sse.append(
                        {
                            "turn_id": str(row.id),
                            "thread_id": thread_id,
                            "reason": reason,
                            "duration_ms": duration_ms,
                        }
                    )
            # 抢占登记（裁决 A）：打断后新轮插队——被打断轮 canceled 后执行槽归
            # 新轮，既有 queued 轮顺延到新轮终态之后（_can_start 消费本标记）
            self._preempt_turns[thread_id] = turn_id
        return decision

    # ---- 协作式取消（api.md §2.7）----

    async def cancel_turn(
        self, turn_id: str, *, user_id: str, reason: str = "user"
    ) -> dict[str, str]:
        """停止轮次：running/pending=登记标志协作式收尾；queued=立即出队+终态。

        - 归属校验（id+user 双条件）→ 404001；终态轮 → 409002（TurnTerminalException）；
        - 响应契约恒 {"turn_id", "status": "canceling"}（canceling 仅为响应信号，
          非 turns.status 枚举值——api.md §2.7 v1.4 注）。
        """
        try:
            turn_uuid = uuid.UUID(turn_id)
        except ValueError as exc:
            raise NotFoundException(
                "轮次不存在", detail=f"非法 turn id：{turn_id!r}"
            ) from exc
        async with self._session_factory() as session:
            row = await session.get(Turn, turn_uuid)
            if row is None or str(row.user_id) != user_id:
                raise NotFoundException(
                    "轮次不存在",
                    detail=f"turn_id={turn_id} 不存在或不属于当前用户",
                )
            status = row.status
            thread_id = str(row.thread_id)
        if status in FINAL_STATUSES:
            raise TurnTerminalException(
                "轮次已处于终态，不可取消",
                detail=f"turn {turn_id} status={status}",
            )
        if status == AWAITING_APPROVAL_STATUS:
            # B22 awaiting 分支（api.md §2.7 v1.37）：无协程不登记标志——条件 UPDATE
            # 直接终态 canceled(user)（与 decide/timeout 共用 awaiting 行锁先到先得，
            # R37）；落败=裁决/超时已先行（轮已 running）→ 落入下方常规标志路径由
            # 阶段 2 事件边界感知。收口序：审批行 canceled（decided_by=system）→
            # approval_resolved(resolved_by=cancel，无 choice 键) → done(canceled)
            # 关通道（api.md §7.4:1083 取消形态）。
            async with self._session_factory() as session:
                stmt = (
                    update(Turn)
                    .where(
                        # 归属已在上方 row.user_id 双条件校验（404001 面）——
                        # 条件 UPDATE 只守 awaiting 竞态（decide/timeout 先行）
                        Turn.id == turn_uuid,
                        Turn.status == AWAITING_APPROVAL_STATUS,
                    )
                    .values(
                        status="canceled",
                        cancel_reason="user",
                        finished_at=datetime.now(UTC),
                    )
                )
                result = cast(Any, await session.execute(stmt))
                if result.rowcount == 1:
                    duration_ms = await self._finalize_cancelled_approval_row(
                        session, turn_uuid
                    )
                    await session.commit()
                else:
                    await session.rollback()
            if result.rowcount == 1:
                ctx_like = _RunContext(turn_id=turn_id, thread_id=thread_id)
                await self._publish_and_persist(
                    ctx_like,
                    "approval_resolved",
                    {"decided_by": "system", "resolved_by": "cancel"},
                )
                await self._publish_and_persist(
                    ctx_like,
                    "done",
                    {
                        "finish": "canceled",
                        "degraded": False,
                        "degraded_reason": None,
                        "duration_ms": duration_ms,
                        "source_count": 0,
                        "usage": {},
                        "cancel_reason": "user",
                    },
                )
                return {"turn_id": turn_id, "status": "canceling"}
            # 竞态落败：轮已 running（裁决/超时先行）——落入常规取消路径
        if status == QUEUED_STATUS:
            # 第二道感知（评审 P1）：读 queued→出队收尾与调度 promote 存在交错窗口
            # ——登记标志后若调度已 promote 并进入执行，入口 pop 走 _finish_canceled，
            # 其条件落库与本方互斥（行锁串行），恒单终态；收口后清理防标志泄漏。
            self._cancel_flags[turn_id] = reason
            await self._finish_canceled(
                str(turn_uuid), thread_id, reason="user"
            )
            self._cancel_flags.pop(turn_id, None)
            self._nudge_thread(thread_id)
        else:
            self._cancel_flags[turn_id] = reason  # pending/running：节点边界感知
        return {"turn_id": turn_id, "status": "canceling"}

    # ---- HITL 审批门（B22/REQ-069，api.md §2.13；data-model.md §1.20）----

    def _sanitize_note(self, note: str | None) -> str | None:
        """note 脱敏（api.md §2.13「过 query 同款 sanitize 管道」/R35 缓解面）。

        - 门控沿 B13 口径：`load_safety_config` 返 None（safety 关/节缺失）→ 原样
          直通（kill switch 单键热更即全链直通——不得做成无条件脱敏）；
        - spec 快照不可用（装配缺失——单测假体调度器无快照）→ fail-open 直通 +
          WARN（装配缺失≠safety 关，观测面留痕）；
        - 脱敏形态与当前轮 query 同口径（detect_pii + sanitize 占位词）——note 进
          synthesis 用户角色（阶段 2 恢复载荷），原文不入审批行。
        """
        if note is None:
            return None
        try:
            spec = self._capture_spec_payload()
        except Exception as exc:  # noqa: BLE001 —— 装配缺失 fail-open 直通
            AgentLog(
                message=f"note sanitize spec 快照不可用（fail-open 直通）：{type(exc).__name__}",
                graph="turn_runner",
            ).warning()
            return note
        safety = load_safety_config(spec)
        if safety is None:
            return note
        return sanitize(note, detect_pii(note))

    async def _finalize_cancelled_approval_row(
        self, session: Any, turn_uuid: uuid.UUID
    ) -> int:
        """cancel awaiting 分支同事务面：审批行 canceled（decided_by=system，§7.2
        cancel 收口口径）+ 返回扣除 awaiting 后的 duration_ms（done payload 用，
        api.md §2.5 v1.37 扣除口径）。"""
        now = datetime.now(UTC)
        approval = (
            await session.scalars(
                select(TurnApproval).where(TurnApproval.turn_id == turn_uuid)
            )
        ).first()
        if approval is not None and approval.status == "pending":
            approval.status = "canceled"
            approval.decided_by = "system"
            approval.responded_at = now
        awaiting_ms = 0
        if approval is not None and approval.requested_at is not None:
            awaiting_ms = max(
                0, int((now - approval.requested_at).total_seconds() * 1000)
            )
        created_row = (
            await session.execute(select(Turn.created_at).where(Turn.id == turn_uuid))
        ).first()
        wall_ms = (
            max(0, int((now - created_row[0]).total_seconds() * 1000))
            if created_row is not None and created_row[0] is not None
            else 0
        )
        return max(0, wall_ms - awaiting_ms)
    # 本段为**事务面**：开行/裁决/过期收口的 DB 状态机。生产调用方=批次 2 后续
    # 段接线完成（docstring 失真清偿⑥，原「暂无生产调用方」注释已过时）：
    # open_approval←_finish_awaiting（阶段 1 门判定 has_hit 收口）；decide_approval
    # ←REST POST /turns/{turn_id}/approval（app/api/v1/turns.py）；collect_expired_
    # approvals←approval_timeout_sweep cron + decide 惰性过期兜底；resume_turn←
    # REST BackgroundTask + 扫描器（阶段 2 astream 载荷重建与 SSE 两帧事件面同在）。

    async def open_approval(
        self,
        turn_id: str,
        *,
        user_id: str,
        verdict: str,
        hits_summary: list[Any],
        previews: list[Any],
        gate_payload: dict[str, Any] | None,
        expires_at: datetime,
        requested_at: datetime | None = None,
    ) -> dict[str, Any]:
        """开行（TurnRunner 阶段 1 门判定 has_hit 后调用）：一事务两写。

        - turns.status → `awaiting_approval`（条件 UPDATE WHERE status='running'
          ——前置=阶段 1 图执行中；violation 是内部不变式破坏，RuntimeError 不进
          契约错误面：本方法无 REST 暴露）；
        - turn_approvals 落 pending 行（verdict/hits_summary/previews/gate_payload
          ——`gate_payload.schema_version` 由写入方按 GATE_PAYLOAD_SCHEMA_VERSION
          盖章，R30 跨进程契约）；
        - **同事务时序注**（data-model.md §1.20 :650）：turns 置 awaiting 与审批行
          pending 写入同一事务同一 commit——异常即整体回滚，零半开态。
        """
        turn_uuid = _uuid_or_404(turn_id, "turn")
        user_uuid = _uuid_or_404(user_id, "user")
        requested = requested_at if requested_at is not None else datetime.now(UTC)
        async with self._session_factory() as session:
            # 幂等防线（防御层——唯一约束 uq_turn_approvals_turn 只做最后防线，不做
            # 第一道）：先查同 turn 既有审批行按行态分派：
            # - 已裁决/审计行（approved/expired/canceled/shadow/no_hit）→ 不覆写既有
            #   裁决、不翻转轮状态，上抛内部信号由挂起收口方按既有裁决语义收口；
            # - pending → 复用既有行原位更新（下方 UPDATE，禁二次 INSERT）；
            # - 无行 → 既有 INSERT 形态逐字节。
            existing = (
                await session.scalars(
                    select(TurnApproval).where(TurnApproval.turn_id == turn_uuid)
                )
            ).first()
            if existing is not None and existing.status != "pending":
                raise _ApprovalGateAlreadyResolvedError(
                    status=str(existing.status),
                    choice=existing.choice,
                    decided_by=existing.decided_by,
                    gate_payload=(
                        dict(existing.gate_payload)
                        if isinstance(existing.gate_payload, Mapping)
                        else None
                    ),
                )
            stmt = (
                update(Turn)
                .where(
                    Turn.id == turn_uuid,
                    Turn.user_id == user_uuid,
                    Turn.status == "running",
                )
                .values(status=AWAITING_APPROVAL_STATUS)
            )
            result = cast(Any, await session.execute(stmt))
            if result.rowcount == 0:
                raise RuntimeError(
                    "open_approval 前置不满足：turn 不在 running 态"
                    f"（turn_id={turn_id}）——门开行只能从阶段 1 图执行中进入"
                )
            if existing is None:
                session.add(
                    TurnApproval(
                        turn_id=turn_uuid,
                        status="pending",
                        verdict=verdict,
                        hits_summary=hits_summary,
                        previews=previews,
                        gate_payload=gate_payload,
                        requested_at=requested,
                        expires_at=expires_at,
                    )
                )
            else:
                # 复用既有 pending 行（一轮一行——UNIQUE(turn_id) 禁 INSERT 第二行）
                existing.verdict = verdict
                existing.hits_summary = hits_summary
                existing.previews = previews
                existing.gate_payload = gate_payload
                existing.requested_at = requested
                existing.expires_at = expires_at
                existing.choice = None
                existing.note = None
                existing.decided_by = None
                existing.responded_at = None
            await session.commit()
        return {"turn_id": turn_id, "turn_status": AWAITING_APPROVAL_STATUS}

    async def open_intake(
        self,
        turn_id: str,
        *,
        user_id: str,
        intent: str,
        brief: dict[str, Any],
        missing_fields: list[str],
        expires_at: datetime | None,
        requested_at: datetime | None = None,
    ) -> dict[str, Any]:
        """intake 门开行（TurnRunner 阶段 1 travel_intake 挂点后调用——对称
        open_approval 形态，钉定书 §四.6）：

        - turns.status → `awaiting_approval`（条件 UPDATE WHERE status='running'
          ——挂起态复用零新状态值，载体=turn_intakes 行；violation 是内部不变式
          破坏，RuntimeError 不进契约错误面）；
        - turn_intakes 行落 pending（UNIQUE(turn_id) 一轮一行——**复检回挂=UPDATE
          既有行**（brief/missing_fields/requested_at/expires_at/resolved_at 同步
          重置，K7）；首趟挂起=INSERT）；expires_at=偏好开启 now()+ask_continue_
          timeout_s / 关闭缺省 NULL（OQ-14——NULL 行不进超时扫描判据）；
        - 同事务时序注（§1.20 :650 同款）：turns 置 awaiting 与 intake 行写入同一
          事务同一 commit——异常即整体回滚，零半开态。
        """
        turn_uuid = _uuid_or_404(turn_id, "turn")
        user_uuid = _uuid_or_404(user_id, "user")
        requested = requested_at if requested_at is not None else datetime.now(UTC)
        async with self._session_factory() as session:
            stmt = (
                update(Turn)
                .where(
                    Turn.id == turn_uuid,
                    Turn.user_id == user_uuid,
                    Turn.status == "running",
                )
                .values(status=AWAITING_APPROVAL_STATUS)
            )
            result = cast(Any, await session.execute(stmt))
            if result.rowcount == 0:
                raise RuntimeError(
                    "open_intake 前置不满足：turn 不在 running 态"
                    f"（turn_id={turn_id}）——intake 挂起只能从图执行中进入"
                )
            row = (
                await session.scalars(
                    select(TurnIntake).where(TurnIntake.turn_id == turn_uuid)
                )
            ).first()
            if row is None:
                session.add(
                    TurnIntake(
                        turn_id=turn_uuid,
                        status="pending",
                        intent=str(intent),
                        brief=dict(brief),
                        missing_fields=list(missing_fields),
                        requested_at=requested,
                        expires_at=expires_at,
                    )
                )
            else:
                row.status = "pending"
                row.intent = str(intent)
                row.brief = dict(brief)
                row.missing_fields = list(missing_fields)
                row.requested_at = requested
                row.expires_at = expires_at
                row.resolved_at = None
            await session.commit()
        return {"turn_id": turn_id, "turn_status": AWAITING_APPROVAL_STATUS}

    async def decide_approval(
        self,
        turn_id: str,
        *,
        user_id: str,
        choice: str,
        note: str | None = None,
        selection: str | None = None,
    ) -> dict[str, Any]:
        """用户裁决（api.md §2.13）：条件 UPDATE 先到先得 + 幂等判读。

        批次 5 travel 形态（钉定书 §四.3）：`gate_kind` 行级判读（载体=审批行
        gate_payload.kind——K6）分派 choice 值域：KB 门轮四值逐字节现状；trip_approval
        门轮三值 approve|adjust|cancel + `selection`（adjust 必填∧∈transport_options
        域）；跨模式混用一律 400001（B22 门轮请求体形状逐字节不变 G3——不传 selection
        的既有调用行为零变化）。travel `cancel`=轮终态 canceled(cancel_reason=user)
        +done 帧关通道（§7.4 travel 序列——approve/adjust=续跑，cancel=收口不恢复）。

        - 归属校验（id+user 双条件 → 404001，不泄漏存在性，cancel_turn 同款）；
        - choice 域校验按门轮 kind 分派（400001——REST 面 pydantic Literal 为第一
          道，本层为程序化调用方第二道 + 行级 kind 判读）；note ≤ hitl.note_max_chars；
        - **条件 UPDATE**（`WHERE status='awaiting_approval'`）：approve/adjust→
          running（阶段 2 恢复）；cancel→canceled 终态。rowcount==1 赢方落审批行；
        - rowcount==0：轮已不在 awaiting——`_classify_repeat_decision` 判读（travel
          三值同 choice 等值幂等、selection 不参与——契约「同 choice」逐字）。
        """
        # note 上限=hitl.note_max_chars 真实消费（评审遗留④批次 5 清偿——原实现
        # 硬编码 500；快照不可用 fail-open 缺省 500，同 _sanitize_note 先例）
        note_limit = 500
        try:
            spec = self._capture_spec_payload()
            note_limit = _note_limit(
                spec.get("hitl") if isinstance(spec, Mapping) else None
            )
        except Exception as exc:  # noqa: BLE001 —— 装配缺失=缺省灰度态
            AgentLog(
                message=f"note 上限 spec 快照不可用（回落缺省 500）：{type(exc).__name__}",
                graph="turn_runner",
            ).warning()
        if note is not None and len(note) > note_limit:
            raise BadRequestException(
                "补充指令过长",
                detail=f"note {len(note)} 字超上限 {note_limit}（note_max_chars）",
            )
        note = self._sanitize_note(note)
        turn_uuid = _uuid_or_404(turn_id, "turn")
        user_uuid = _uuid_or_404(user_id, "user")
        async with self._session_factory() as session:
            # 归属校验先行（id+user 双条件 → 404001，不泄漏存在性——契约 §2.13
            # 错误面与 cancel_turn 同款；只查在先，条件 UPDATE 随后）
            owner_row = (
                await session.execute(
                    select(Turn.id, Turn.thread_id).where(
                        Turn.id == turn_uuid, Turn.user_id == user_uuid
                    )
                )
            ).first()
            if owner_row is None:
                raise NotFoundException(
                    "轮次不存在",
                    detail=f"turn_id={turn_id} 不存在或不属于当前用户",
                )
            thread_id = str(owner_row.thread_id)
            # 行级 kind 判读先于 choice 域校验（K6——判据载体=审批行 gate_payload.kind）
            approval = (
                await session.scalars(
                    select(TurnApproval).where(TurnApproval.turn_id == turn_uuid)
                )
            ).first()
            gate_kind = _resolve_gate_kind(
                approval.gate_payload if approval is not None else None
            )
            gate_payload = approval.gate_payload if approval is not None else None
            _validate_travel_decision(
                gate_kind=gate_kind,
                choice=choice,
                selection=selection,
                gate_payload=gate_payload,
            )
            # adjust 选中值随裁决落行内 gate_payload（R-T6 零 DDL——selection 无
            # 独立列，行载体单一事实源供 resume 重建链读取）
            if (
                approval is not None
                and gate_kind == "trip_approval"
                and selection is not None
                and isinstance(gate_payload, Mapping)
            ):
                approval.gate_payload = {**dict(gate_payload), "selection": str(selection)}
            # 惰性过期兜底（评审遗留⑤批次 5 清偿）：审批行 pending 且已过
            # expires_at 而扫描器未及（≤30s 窗口）——approval 端点本身即惰性
            # 判定点（approval_timeout_sweep 模块口径「惰性判定为主，扫描兜底」），
            # 按行级 on_timeout 语义先行收口（KB hybrid→轮回 running / KB cancel 或
            # travel cancel→canceled），裁决随后经 rowcount==0 落 409008「超时后
            # 再到的人为裁决」（api.md §2.13；并发裁决先行竞态下 collect 条件
            # UPDATE 落败零触碰，本端点条件 UPDATE 同样落败 → 同码，先到先得 R37 不变）
            moment = datetime.now(UTC)
            stale = (
                await session.scalars(
                    select(TurnApproval).where(
                        TurnApproval.turn_id == turn_uuid,
                        TurnApproval.status == "pending",
                        TurnApproval.expires_at <= moment,
                    )
                )
            ).first()
            if stale is not None:
                await self.collect_expired_approvals(now=moment)
            # 条件 UPDATE：cancel 臂收口终态；approve/adjust 臂置 running
            if gate_kind == "trip_approval" and choice == "cancel":
                stmt = (
                    update(Turn)
                    .where(
                        Turn.id == turn_uuid,
                        Turn.user_id == user_uuid,
                        Turn.status == AWAITING_APPROVAL_STATUS,
                    )
                    .values(
                        status="canceled",
                        cancel_reason="user",
                        finished_at=datetime.now(UTC),
                    )
                )
            else:
                stmt = (
                    update(Turn)
                    .where(
                        Turn.id == turn_uuid,
                        Turn.user_id == user_uuid,
                        Turn.status == AWAITING_APPROVAL_STATUS,
                    )
                    .values(status="running")
                )
            result = cast(Any, await session.execute(stmt))
            if result.rowcount == 1:
                # 审批行按 turn_id 列定位（UNIQUE(turn_id) 一轮一行；session.get 是
                # PK=id 查找，这里手里是 turn id——不能误用）
                if approval is None:
                    # turns awaiting 但审批行缺失=不变式破坏（open_approval 同事务
                    # 两写保证两行齐在）——整体回滚（未 commit 即退出 async with）
                    raise ApprovalConflictException(
                        "轮次不在待审批态或审批裁决冲突",
                        detail=f"turn {turn_id} awaiting 但审批行缺失（不变式破坏）",
                    )
                if gate_kind == "trip_approval" and choice == "cancel":
                    # 用户 cancel 裁决=审批行 canceled 收口（api.md §2.5「status=
                    # canceled 的审批行 approval 键整体省略」+ §2.7 cancel 面同口径
                    # _finalize_cancelled_approval_row 先例；_classify_repeat_decision
                    # 语义「取消记录一律 conflict」同向——置 approved 会投影出自相矛盾
                    # 的 {status:"approved", choice:"cancel"} 并把重复 cancel 误判幂等）
                    approval.status = "canceled"
                    approval.choice = choice
                    approval.note = note
                    approval.decided_by = "user"
                    approval.responded_at = datetime.now(UTC)
                    awaiting_ms = (
                        max(0, int((approval.responded_at - approval.requested_at).total_seconds() * 1000))
                        if approval.requested_at is not None else 0
                    )
                    created_at = await session.scalar(
                        select(Turn.created_at).where(Turn.id == turn_uuid)
                    )
                    wall_ms = (
                        max(0, int((moment - created_at).total_seconds() * 1000))
                        if created_at is not None else 0
                    )
                    await session.commit()
                    ctx_like = _RunContext(turn_id=turn_id, thread_id=thread_id)
                    # approval_resolved（choice=cancel，decided_by=user）+ done 关通道
                    # （§7.4 travel 序列 cancel 臂——先落库后发布不变式）
                    await self._publish_and_persist(
                        ctx_like,
                        "approval_resolved",
                        {"choice": choice, "decided_by": "user", "resolved_by": "submit"},
                    )
                    await self._publish_and_persist(
                        ctx_like,
                        "done",
                        {
                            "finish": "canceled",
                            "degraded": False,
                            "degraded_reason": None,
                            "duration_ms": max(0, wall_ms - awaiting_ms),
                            "source_count": 0,
                            "usage": {},
                            "cancel_reason": "user",
                        },
                    )
                    return {
                        "turn_id": turn_id,
                        "status": "canceled",
                        "choice": choice,
                        "idempotent": False,
                    }
                approval.status = "approved"
                approval.choice = choice
                approval.note = note
                approval.decided_by = "user"
                approval.responded_at = datetime.now(UTC)
                await session.commit()
                # approval_resolved（api.md §7.2——裁决提交路径；先落库后发布不变式；
                # travel 门轮 next_stage=write（approve/adjust 直达 writer 重建链））
                resolved_payload: dict[str, Any] = {
                    "choice": choice,
                    "decided_by": "user",
                    "resolved_by": "submit",
                }
                resolved_payload["next_stage"] = (
                    "write" if gate_kind == "trip_approval" else "search"
                )
                await self._publish_and_persist(
                    _RunContext(turn_id=turn_id, thread_id=thread_id),
                    "approval_resolved",
                    resolved_payload,
                )
                return {
                    "turn_id": turn_id,
                    "status": "running",
                    "choice": choice,
                    "idempotent": False,
                }
            recorded = (
                await session.scalars(
                    select(TurnApproval).where(TurnApproval.turn_id == turn_uuid)
                )
            ).first()
            outcome = _classify_repeat_decision(
                recorded_status=None if recorded is None else recorded.status,
                recorded_choice=None if recorded is None else recorded.choice,
                recorded_decided_by=None if recorded is None else recorded.decided_by,
                submitted_choice=choice,
            )
            if outcome == "idempotent":
                assert recorded is not None  # classifier 只对 approved+user 判幂等
                return {
                    "turn_id": turn_id,
                    "status": "running",
                    "choice": recorded.choice,
                    "idempotent": True,
                }
            raise ApprovalConflictException(
                "轮次不在待审批态或审批裁决冲突",
                detail=(
                    f"turn {turn_id} 条件推进落败（非 awaiting / 已按其他 choice 裁决"
                    " / 已超时收口）"
                ),
            )

    async def collect_expired_approvals(
        self, *, now: datetime | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        """惰性过期收口（**双载体**——签名不变，钉定书 §四.3；R32 审批死轮缓解）。

        - **turn_approvals 臂**（签名形态逐字保留）：扫 pending ∧ expires_at<now
          （部分索引判据面）；**行级 on_timeout 分派**（K6 行级判据）：KB 门行
          （kind=None）读 `hitl.on_timeout`（hybrid 缺省/cancel/非法回落 hybrid）；
          **trip_approval 门行读 `travel.approval.on_timeout`——值域 {cancel} 唯一
          策略（红线=裁决门禁止静默放行）** → choice="cancel"/decided_by=timeout/
          轮 canceled+cancel_reason="timeout"（api.md §2.13 travel 形态 :496）；
        - **turn_intakes 臂**（OQ-14 批次 5 同体扩展——B22 30s cron 同体）：扫
          pending ∧ expires_at 非空 ∧ 到期（部分索引 WHERE 条件同构）∧ 偏好开启
          （注入缝 provider——关闭缺省/查询异常 fail-open False→NULL 行与关闭态
          行永不收口）→ 行 assisted + resolved_at + 轮置 running + 发布
          intake_resolved(resolution=timeout_assist, brief=assist 兜底 brief
          ——节点复检共用 build_assist_brief 防两源漂移）；
        - 逐行条件 UPDATE turns（WHERE status='awaiting_approval'）先到先得；
          rowcount==0（并发裁决已收口/轮已非 awaiting）→ 跳过且不动行；
        - 单事务批量 commit；**先落库后发布**（approval_resolved/intake_resolved
          + cancel 臂 done 关通道）；返回收口清单（含 carrier 标记；cancel 条目
          resume_turn 自然 no-op——非 running；intake 条目 resume_turn 分派
          intake 复检路径 timeout_assist 臂）。
        """
        moment = now if now is not None else datetime.now(UTC)
        try:
            spec = self._capture_spec_payload()
        except Exception as exc:  # noqa: BLE001 —— 快照不可用=缺省灰度态
            AgentLog(
                message=f"collect on_timeout spec 快照不可用（回落 hybrid）：{type(exc).__name__}",
                graph="turn_runner",
            ).warning()
            spec = {}
        hitl = (
            spec.get("hitl") if isinstance(spec, Mapping) else None
        )
        hitl = hitl if isinstance(hitl, Mapping) else {}
        on_timeout = _resolve_on_timeout(hitl)
        travel_section = (
            spec.get("travel") if isinstance(spec, Mapping) else None
        )
        travel_section = travel_section if isinstance(travel_section, Mapping) else {}
        travel_approval = (
            travel_section.get("approval")
            if isinstance(travel_section.get("approval"), Mapping)
            else {}
        )
        # travel.approval.on_timeout 值域 {cancel} 唯一策略（红线钉字三处同源——
        # nacos validator 枚举外拒收之外的运行面回落 cancel，永不放行）
        travel_on_timeout = (
            "cancel"
            if not isinstance(travel_approval, Mapping)
            or travel_approval.get("on_timeout") in (None, "cancel")
            else "cancel"
        )
        collected: list[dict[str, Any]] = []
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(TurnApproval, Turn.created_at, Turn.thread_id)
                    .join(Turn, Turn.id == TurnApproval.turn_id)
                    .where(
                        TurnApproval.status == "pending",
                        TurnApproval.expires_at < moment,
                    )
                    .limit(limit)
                )
            ).all()
            for approval, created_at, thread_id in rows:
                is_travel = _resolve_gate_kind(approval.gate_payload) == "trip_approval"
                row_on_timeout = travel_on_timeout if is_travel else on_timeout
                stmt = (
                    update(Turn)
                    .where(
                        Turn.id == approval.turn_id,
                        Turn.status == AWAITING_APPROVAL_STATUS,
                    )
                    .values(
                        status="canceled" if row_on_timeout == "cancel" else "running",
                        **(
                            {
                                # cancel_reason=timeout（api.md §2.5 v1.38 第 4 值——
                                # 审批等待超时静默收口，区别于用户取消的 "user"）
                                "cancel_reason": "timeout",
                                "finished_at": moment,
                            }
                            if row_on_timeout == "cancel"
                            else {}
                        ),
                    )
                )
                result = cast(Any, await session.execute(stmt))
                if result.rowcount == 0:
                    continue  # 并发裁决先行赢——审批行由赢方收口，本扫描零触碰
                if row_on_timeout == "cancel":
                    approval.status = "canceled"
                    # travel 门超时 choice=cancel（api.md §2.13 :496 travel 形态；
                    # KB cancel 收口 choice=None 现状逐字）
                    approval.choice = "cancel" if is_travel else None
                    approval.decided_by = APPROVAL_TIMEOUT_DECIDED_BY
                    approval.responded_at = moment
                    awaiting_ms = (
                        max(
                            0,
                            int(
                                (moment - approval.requested_at).total_seconds() * 1000
                            ),
                        )
                        if approval.requested_at is not None
                        else 0
                    )
                    wall_ms = (
                        max(0, int((moment - created_at).total_seconds() * 1000))
                        if created_at is not None
                        else 0
                    )
                    duration_ms = max(0, wall_ms - awaiting_ms)
                    collected.append(
                        {
                            "turn_id": str(approval.turn_id),
                            "thread_id": str(thread_id),
                            "choice": approval.choice,
                            "decided_by": APPROVAL_TIMEOUT_DECIDED_BY,
                            "on_timeout": "cancel",
                            "duration_ms": duration_ms,
                        }
                    )
                else:
                    approval.status = "expired"
                    approval.choice = APPROVAL_TIMEOUT_CHOICE
                    approval.decided_by = APPROVAL_TIMEOUT_DECIDED_BY
                    approval.responded_at = moment
                    collected.append(
                        {
                            "turn_id": str(approval.turn_id),
                            "thread_id": str(thread_id),
                            "choice": APPROVAL_TIMEOUT_CHOICE,
                            "decided_by": APPROVAL_TIMEOUT_DECIDED_BY,
                            "on_timeout": "hybrid",
                        }
                    )
            # turn_intakes 臂（OQ-14）：expires_at 非空 ∧ 到期 ∧ 偏好开启 → timeout_assist
            intake_rows = (
                await session.execute(
                    select(TurnIntake, Turn.created_at, Turn.thread_id, Turn.user_id)
                    .join(Turn, Turn.id == TurnIntake.turn_id)
                    .where(
                        TurnIntake.status == "pending",
                        TurnIntake.expires_at.is_not(None),
                        TurnIntake.expires_at < moment,
                    )
                    .limit(limit)
                )
            ).all()
            for intake_row, created_at, thread_id, turn_user_id in intake_rows:
                if not await self._ask_continue_enabled(str(turn_user_id)):
                    continue  # 偏好关闭（缺省）——不收口（一直挂起=现状语义）
                stmt = (
                    update(Turn)
                    .where(
                        Turn.id == intake_row.turn_id,
                        Turn.status == AWAITING_APPROVAL_STATUS,
                    )
                    .values(status="running")
                )
                result = cast(Any, await session.execute(stmt))
                if result.rowcount == 0:
                    continue  # 并发裁决先行赢——本扫描零触碰
                # 行载体同源写回（评审 P2——docstring「防两源漂移」兑现）：assist 兜底
                # 合并 brief 先写回 turn_intakes.brief 再入收口清单，SSE intake_resolved
                # 事件/§2.5 已收口投影/§2.16 线程 brief 三源与行单一事实源同形
                # （api.md §7.2「brief…与 turn_intakes.brief 列同形」钉字）
                merged_brief = _contract_intake_brief(
                    build_assist_brief(
                        dict(intake_row.brief or {}),
                        list(intake_row.missing_fields or []),
                    )
                )
                intake_row.status = "assisted"
                intake_row.resolved_at = moment
                intake_row.brief = merged_brief
                collected.append(
                    {
                        "turn_id": str(intake_row.turn_id),
                        "thread_id": str(thread_id),
                        "choice": None,
                        "decided_by": APPROVAL_TIMEOUT_DECIDED_BY,
                        "on_timeout": "timeout_assist",
                        "carrier": "intake",
                        "brief": merged_brief,
                        "missing_fields": list(intake_row.missing_fields or []),
                    }
                )
            if collected:
                await session.commit()
                # 收口事件面（先落库后发布不变式）：approval 臂 approval_resolved
                #（travel 超时带 choice=cancel）+cancel 臂 done 关通道；intake 臂
                # intake_resolved(timeout_assist, brief=assist 兜底)
                for item in collected:
                    if item.get("carrier") == "intake":
                        await self._publish_and_persist(
                            _RunContext(
                                turn_id=item["turn_id"], thread_id=item["thread_id"]
                            ),
                            "intake_resolved",
                            {
                                "resolution": "timeout_assist",
                                # 收口清单已携带行载体合并 brief（写回同源）——事件直引
                                # 不再二次合并（P2 两源漂移清偿）
                                "brief": item["brief"],
                            },
                        )
                        continue
                    resolved_payload: dict[str, Any] = {
                        "decided_by": item["decided_by"],
                        "resolved_by": "timeout",
                    }
                    if item["choice"] is not None:
                        resolved_payload["choice"] = item["choice"]
                        resolved_payload["next_stage"] = "search"
                    await self._publish_and_persist(
                        _RunContext(
                            turn_id=item["turn_id"], thread_id=item["thread_id"]
                        ),
                        "approval_resolved",
                        resolved_payload,
                    )
                    if item.get("on_timeout") == "cancel":
                        await self._publish_and_persist(
                            _RunContext(
                                turn_id=item["turn_id"], thread_id=item["thread_id"]
                            ),
                            "done",
                            {
                                "finish": "canceled",
                                "degraded": False,
                                "degraded_reason": None,
                                "duration_ms": item["duration_ms"],
                                "source_count": 0,
                                "usage": {},
                                # 同轮 cancel_reason=timeout（§2.5 v1.38 第 4 值）
                                "cancel_reason": "timeout",
                            },
                        )
        return collected

    async def _ask_continue_enabled(self, user_id: str) -> bool:
        """「提问后继续」偏好判据（注入缝 fail-open——钉定书 §四.4）：provider 缺席
        （缺省装配缝未接线）→ False（关闭态=一直挂起=现状语义，两序皆安全）；查询
        异常视同关闭（不阻塞扫描批内其余行）。"""
        provider = self._ask_continue_provider
        if provider is None:
            return False
        try:
            return bool(await provider(user_id))
        except Exception as exc:  # noqa: BLE001 —— fail-open（关闭态同向）
            AgentLog(
                message=(
                    f"ask_continue provider 查询异常（视同关闭）："
                    f"{type(exc).__name__}"
                ),
                graph="turn_runner",
            ).warning()
            return False

    # ---- intake 门事务面（api.md §2.15/§2.16——钉定书 §四.1/§四.2 签名逐字）----

    async def _intake_snapshot(
        self, session: Any, turn_uuid: uuid.UUID
    ) -> tuple[set[str], list[dict[str, Any]]]:
        """intake 键域快照（K10——挂起时 registry_version 代次）：intake_requested
        落库事件 fields[] 键集（挂起代次注册表全文——契约钉 fields[]=注册表 20 项
        全文镜像）；事件缺席 → 当次 spec 快照注册表键集（fail-open）。"""
        key_domain: set[str] = set()
        event_row = (
            await session.scalars(
                select(TurnEvent)
                .where(
                    TurnEvent.turn_id == turn_uuid,
                    TurnEvent.event_type == "intake_requested",
                )
                .order_by(TurnEvent.seq.desc())
            )
        ).first()
        registry_fields: list[dict[str, Any]] = []
        if event_row is not None and isinstance(event_row.payload, Mapping):
            fields = event_row.payload.get("fields")
            if isinstance(fields, list):
                for entry in fields:
                    if isinstance(entry, Mapping) and entry.get("key"):
                        key_domain.add(str(entry["key"]))
                        registry_fields.append(
                            {"key": str(entry["key"]), "tier": int(entry.get("tier") or 3)}
                        )
        if not key_domain:
            registry, _rules, _floor = resolve_intake_config(self._capture_spec_payload())
            key_domain = {str(entry["key"]) for entry in registry}
            registry_fields = [
                {"key": str(entry.get("key")), "tier": int(entry.get("tier") or 3)}
                for entry in registry
            ]
        return key_domain, registry_fields

    async def submit_intake(
        self,
        turn_id: str,
        *,
        user_id: str,
        answers: dict[str, Any],
        assist_fields: list[str],
    ) -> dict[str, Any]:
        """intake 表单提交（api.md §2.15——钉定书 §四.1 签名逐字）。

        - 校验（服务层第二道）：answers 键 ⊆ 挂起代次注册表键域 / 值类型 /
          assist 同域 / 两键集交集空——违规 400001；
        - 归属：id+user 双条件→404001；载体判读：turn_intakes 行缺失或非 pending
          →409008（intake 载体措辞 detail——复用 ApprovalConflictException 同码件
          零新领域异常，钉定书 §三 B7）；
        - 惰性过期兜底：pending ∧ expires_at≤now → 先 collect（偏好开启收口
          timeout_assist）再落 409008「超时后再到」（§5.4-3 双载体惰性判定对齐）；
        - 幂等：行 answered/assisted ∧ 同载荷（brief 同源重建比较——`_intake_
          submission_matches_brief`）→ 200 idempotent；异载荷→409008；
        - 赢方（条件 UPDATE turns awaiting→running rowcount==1）：answers 合并
          brief（source=user）/assist_fields 经 build_assist_brief 合并（source=
          assist+assumptions 醒目标注）；行 status=answered（有 answers）|assisted
          （仅 assist 或零答案）；resolved_at 落值；**missing_fields/expires_at
          保留供审计不清空**（data-model §1.24 收口注）；先落库后发布
          intake_resolved(resolution=submitted, brief=合并后 brief)；
        - 响应 status=复检预判现态（api.md §2.15「running 或仍挂起态」G3 两值）：
          合并后 tier1 仍缺（防死循环收口面在节点复检臂）→ "awaiting_approval"；
          齐 → "running"。
        """
        turn_uuid = _uuid_or_404(turn_id, "turn")
        user_uuid = _uuid_or_404(user_id, "user")
        async with self._session_factory() as session:
            owner_row = (
                await session.execute(
                    select(Turn.id, Turn.thread_id).where(
                        Turn.id == turn_uuid, Turn.user_id == user_uuid
                    )
                )
            ).first()
            if owner_row is None:
                raise NotFoundException(
                    "轮次不存在",
                    detail=f"turn_id={turn_id} 不存在或不属于当前用户",
                )
            thread_id = str(owner_row.thread_id)
            intake_row = (
                await session.scalars(
                    select(TurnIntake).where(TurnIntake.turn_id == turn_uuid)
                )
            ).first()
            if intake_row is None:
                raise ApprovalConflictException(
                    "轮次不在待作答态或表单裁决冲突",
                    detail=f"turn {turn_id} 无 intake 载体行（非 intake 门轮）",
                )
            key_domain, registry_fields = await self._intake_snapshot(session, turn_uuid)
            normalized_answers, normalized_assist = _validate_intake_payload(
                answers=dict(answers or {}),
                assist_fields=list(assist_fields or []),
                key_domain=key_domain,
            )
            moment = datetime.now(UTC)
            # 惰性过期兜底（§5.4-3 intake 臂）：pending ∧ expires_at≤now → 先收口
            if (
                intake_row.status == "pending"
                and intake_row.expires_at is not None
                and intake_row.expires_at <= moment
            ):
                await self.collect_expired_approvals(now=moment)
                await session.refresh(intake_row)
            if intake_row.status in ("answered", "assisted"):
                # 幂等判读（同载荷深比较——brief 同源重建）
                if _intake_submission_matches_brief(
                    answers=normalized_answers,
                    assist_fields=normalized_assist,
                    brief=intake_row.brief or {},
                ):
                    turn_status = await session.scalar(
                        select(Turn.status).where(Turn.id == turn_uuid)
                    )
                    status = str(turn_status or "running")
                    if status not in ("running", "awaiting_approval"):
                        # 轮已终态（completed/canceled/degraded/failed）后的同载荷
                        # 网络重试：响应 G3 两值域钳制（IntakeSubmitData.status
                        # Literal——api.md §2.15「恒 running 或仍挂起态」；终态轮
                        # 复检语义上已完结，非挂起即归 running）
                        status = "running"
                    return {
                        "turn_id": turn_id,
                        "status": status,
                        "idempotent": True,
                    }
                raise ApprovalConflictException(
                    "轮次不在待作答态或表单裁决冲突",
                    detail=f"turn {turn_id} intake 行已收口（status={intake_row.status}）",
                )
            if intake_row.status != "pending":
                raise ApprovalConflictException(
                    "轮次不在待作答态或表单裁决冲突",
                    detail=f"turn {turn_id} intake 行 status={intake_row.status}（非挂起态）",
                )
            brief = dict(intake_row.brief or {})
            fields = dict(brief.get("fields") or {})
            for key, value in normalized_answers.items():
                fields[key] = {"value": value, "source": "user"}
            brief["fields"] = fields
            if normalized_assist:
                # 「帮我建议」假设模式合并（OQ-14——assumptions 醒目标注同源 helper）
                brief = build_assist_brief(brief, normalized_assist)
            merged_missing = [
                entry["key"]
                for entry in registry_fields
                if int(entry.get("tier") or 3) == 1
                and (
                    not isinstance(fields.get(entry["key"]), Mapping)
                    or not str(fields[entry["key"]].get("value") or "").strip()
                )
            ]
            stmt = (
                update(Turn)
                .where(
                    Turn.id == turn_uuid,
                    Turn.user_id == user_uuid,
                    Turn.status == AWAITING_APPROVAL_STATUS,
                )
                .values(status="running")
            )
            result = cast(Any, await session.execute(stmt))
            if result.rowcount == 0:
                raise ApprovalConflictException(
                    "轮次不在待作答态或表单裁决冲突",
                    detail=f"turn {turn_id} 条件推进落败（非 awaiting/已收口）",
                )
            intake_row.status = "answered" if normalized_answers else "assisted"
            # 契约形状归一（P1-A——合并存量行 brief 时一并归一落库：行载体自愈 +
            # 事件/投影读面同形；l0/l1/confidence 内部形态不出列）
            merged_contract_brief = _contract_intake_brief(brief)
            intake_row.brief = merged_contract_brief
            intake_row.resolved_at = moment
            await session.commit()
            await self._publish_and_persist(
                _RunContext(turn_id=turn_id, thread_id=thread_id),
                "intake_resolved",
                {"resolution": "submitted", "brief": merged_contract_brief},
            )
            # 复检预判现态（G3 两值 Literal）：仍缺 tier1 → 复检臂将再挂
            return {
                "turn_id": turn_id,
                "status": "awaiting_approval" if merged_missing else "running",
                "idempotent": False,
            }

    async def resume_intake(self, turn_id: str) -> dict[str, Any] | None:
        """intake 复检恢复（submit 路径 BackgroundTask 入口——钉定书 §四.1/§四.6；
        travel_intake 复检：过门→续跑 stage(intake,done) 起 / 仍缺项→再挂
        intake_requested 行回 pending 重置 / 目的地空不可假设→「缺目的地未规划」
        completed 收尾——防死循环收口归节点复检臂）。"""
        turn_uuid = _uuid_or_404(turn_id, "turn")
        async with self._session_factory() as session:
            row = await session.get(Turn, turn_uuid)
            intake_row = (
                await session.scalars(
                    select(TurnIntake).where(TurnIntake.turn_id == turn_uuid)
                )
            ).first()
            if (
                row is None
                or row.status != "running"
                or intake_row is None
                or intake_row.status not in ("answered", "assisted")
            ):
                return None  # 重复 resume / 竞态收口——零副作用退出
            registry_fields = await self._intake_registry_fields(session, turn_uuid)
        await self._execute_turn(
            row,
            resume={
                "intake_resume": {
                    "brief": dict(intake_row.brief or {}),
                    "registry_fields": registry_fields,
                    # submit 路径显式 False（防死循环收口臂仅超时兜底合法——K4：
                    # timeout_assist 自动续跑仅 intake 载体超时路径）
                    "timeout_assist": False,
                }
            },
        )
        return {"turn_id": turn_id, "status": "running"}

    async def latest_thread_intake(
        self, thread_id: str, *, user_id: str
    ) -> dict[str, Any] | None:
        """线程最近有效 intake brief（api.md §2.16——钉定书 §四.2 签名逐字）。

        - 判定：status ∈ {answered, assisted} 中 resolved_at 最新一行（pending/
          passthrough/canceled 不入选）；查询 JOIN turns.thread_id（无 thread_id
          冗余列——OQ-9/data-model §1.24:907）；
        - 归属：线程不存在/越权→404001（不泄漏存在性）；只读无副作用；
        - 无有效行→None（REST data:null 非 404——契约 :573）；投影键恰=api.md
          :564-570 八键。
        """
        try:
            thread_uuid = uuid.UUID(thread_id)
            user_uuid = uuid.UUID(user_id)
        except ValueError as exc:
            raise NotFoundException(
                "线程不存在", detail=f"非法 thread/user id：{thread_id!r}"
            ) from exc
        async with self._session_factory() as session:
            thread_row = (
                await session.execute(
                    select(Thread.id).where(
                        Thread.id == thread_uuid, Thread.user_id == user_uuid
                    )
                )
            ).first()
            if thread_row is None:
                raise NotFoundException(
                    "线程不存在",
                    detail=f"thread_id={thread_id} 不存在或不属于当前用户",
                )
            row = (
                await session.execute(
                    select(TurnIntake)
                    .join(Turn, Turn.id == TurnIntake.turn_id)
                    .where(
                        Turn.thread_id == thread_uuid,
                        Turn.user_id == user_uuid,
                        TurnIntake.status.in_(("answered", "assisted")),
                    )
                    .order_by(TurnIntake.resolved_at.desc())
                    .limit(1)
                )
            ).scalars().first()
        if row is None:
            return None
        return {
            "turn_id": str(row.turn_id),
            "status": str(row.status),
            "intent": str(row.intent),
            # 契约形状归一（P1-A——§2.16 ThreadIntakeBrief→IntakeFieldValue.source
            # Literal 校验面：l0/l1 内部值/confidence 内部键不出读面）
            "brief": _contract_intake_brief(row.brief),
            "missing_fields": list(row.missing_fields or []),
            "requested_at": row.requested_at.isoformat() if row.requested_at else None,
            "resolved_at": row.resolved_at.isoformat() if row.resolved_at else None,
        }

    async def _finish_intake_awaiting(
        self, ctx: _RunContext, final_state: dict[str, Any]
    ) -> None:
        """travel intake 门挂起收口（批次 5——_finish_awaiting 同构，载体=turn_intakes）：

        - 取消竞态先决：有标志=取消已发生——直接 canceled 收尾（零挂起行）；
        - open_intake（一事务两写：turns→awaiting_approval + turn_intakes 行
          pending；复检回挂=UPDATE 既有行重置——K7）；expires_at=偏好开启
          now()+ask_continue_timeout_s（轮级 spec 快照）/关闭缺省 NULL（OQ-14）；
        - awaiting usage/timing 快照预写（复检趟跨阶段合计——_finish_awaiting
          同款口径）；
        - **落库后发布** intake_requested（先落库后发布不变式；payload=节点组装
          载荷+expires_at 注入——偏好开启携带、关闭键省略）；
        - 协程释放：零终态落库零 done 零 close——SSE 仅心跳。
        """
        turn_id = ctx.turn_id
        thread_id = ctx.thread_id
        cancel_reason = self._cancel_flags.pop(turn_id, None)
        if cancel_reason is not None:
            await self._finish_canceled(
                turn_id,
                thread_id,
                reason=cancel_reason,
                source_count=ctx.sources_count,
                stages=ctx.stages,
                thinking_segments=ctx.thinking_segments,
            )
            self._nudge_thread(thread_id)
            return
        # 偏好供料经注入缝（§四.4——provider 缺席/异常=关闭态 NULL 一直挂起）
        ask_continue_enabled = await self._ask_continue_enabled(
            str(ctx.user_id) if ctx.user_id else ""
        )
        timeout_s = self._intake_ask_continue_timeout_s(ctx.spec_payload)
        requested_at = datetime.now(UTC)
        expires_at = (
            requested_at + timedelta(seconds=timeout_s) if ask_continue_enabled else None
        )
        payload = final_state.get("intake_requested")
        payload = dict(payload) if isinstance(payload, Mapping) else {}
        brief = final_state.get("travel_brief")
        brief = dict(brief) if isinstance(brief, Mapping) else {}
        intent = str(brief.get("intent") or "new_trip")
        missing_fields = [str(m) for m in (payload.get("missing_fields") or [])]
        try:
            await self.open_intake(
                turn_id,
                user_id=str(ctx.user_id) if ctx.user_id else "",
                intent=intent,
                brief=brief,
                missing_fields=missing_fields,
                expires_at=expires_at,
                requested_at=requested_at,
            )
        except RuntimeError:
            # 并发取消已在 open_intake 前把轮收口（running 前置落败）——零事件退出
            AgentLog(
                message="intake 挂起开行竞态落败（轮已收口）——零事件退出",
                graph="turn_runner",
            ).warning()
            return
        late_cancel = self._cancel_flags.pop(turn_id, None)
        if late_cancel is not None:
            await self._cancel_awaiting_turn(turn_id, thread_id, late_cancel, ctx)
            return
        # awaiting 快照预写（usage/timing——复检趟 usage restore_totals/终态
        # merge_stages 消费，_finish_awaiting 同款口径）
        await self._prewrite_awaiting_snapshot(ctx)
        if ask_continue_enabled and expires_at is not None:
            payload["expires_at"] = expires_at.isoformat()
        await self._publish_and_persist(ctx, "intake_requested", payload)

    async def _finish_trip_approval_awaiting(
        self, ctx: _RunContext, final_state: dict[str, Any]
    ) -> None:
        """travel trip_approval 门挂起收口（批次 5——B22 _finish_awaiting 同构，
        载体=turn_approvals 行 gate_payload={schema_version:2, kind:"trip_approval",
        …} 复用零 DDL，R-T6）：

        - 取消竞态先决同款；open_approval（verdict=触发源 budget|transport|conflict、
          expires_at=now()+travel.approval.timeout_s 轮级 spec 快照 600）；
        - awaiting usage/timing 快照预写；
        - **落库后发布** approval_requested（gate_kind:"trip_approval" 判别键 +
          conflicts/budget_overage?/transport_options? 三可选键——空列表键省略，
          api.md §7.2:1167 键可省先例）；红线：裁决门禁止静默放行——超时唯一
          策略 cancel（collect 臂承担）。
        """
        turn_id = ctx.turn_id
        thread_id = ctx.thread_id
        cancel_reason = self._cancel_flags.pop(turn_id, None)
        if cancel_reason is not None:
            await self._finish_canceled(
                turn_id,
                thread_id,
                reason=cancel_reason,
                source_count=ctx.sources_count,
                stages=ctx.stages,
                thinking_segments=ctx.thinking_segments,
            )
            self._nudge_thread(thread_id)
            return
        payload = dict(final_state.get("trip_gate_payload") or {})
        verdict = str(final_state.get("trip_gate_verdict") or "conflict")
        timeout_s = self._travel_approval_timeout_s(ctx.spec_payload)
        requested_at = datetime.now(UTC)
        expires_at = requested_at + timedelta(seconds=timeout_s)
        try:
            await self.open_approval(
                turn_id,
                user_id=str(ctx.user_id) if ctx.user_id else "",
                verdict=verdict,
                hits_summary=[],
                previews=[],
                gate_payload=payload,
                expires_at=expires_at,
                requested_at=requested_at,
            )
        except RuntimeError:
            AgentLog(
                message="trip_approval 挂起开行竞态落败（轮已收口）——零事件退出",
                graph="turn_runner",
            ).warning()
            return
        except _ApprovalGateAlreadyResolvedError as exc:
            # 幂等防线命中（同 turn 审批行已存在且非 pending——如 approve 后 resume
            # 误重入 conflict 再挂门的回归场景）：不二次挂门、不盲 INSERT——按既有
            # 裁决语义收口（approve/adjust→续跑出票；cancel→canceled 终态）
            await self._resume_existing_decided_gate(ctx, exc)
            return
        late_cancel = self._cancel_flags.pop(turn_id, None)
        if late_cancel is not None:
            await self._cancel_awaiting_turn(turn_id, thread_id, late_cancel, ctx)
            return
        # K7「passthrough 也落一行」的挂门前时机（评审 P2-d）：brief 齐备直通轮在
        # trip 门挂起时无 turn_intakes 行（_persist_intake_passthrough_row 仅该轮
        # 终态可达）——此处预写 brief 行，approve 重建链 _resume_trip_approval_turn
        # 经行读 brief（:3880）不落空（否则 plan 诚实缺席→writer 兜底渲染降级）
        brief_state = final_state.get("travel_brief")
        if isinstance(brief_state, Mapping):
            await self._prewrite_intake_brief_row(turn_id, brief_state)
        await self._prewrite_awaiting_snapshot(ctx)
        event_payload: dict[str, Any] = {
            "expires_at": expires_at.isoformat(),
            "gate_kind": TRIP_GATE_KIND,
        }
        conflicts = payload.get("conflicts")
        if isinstance(conflicts, list) and conflicts:
            event_payload["conflicts"] = conflicts
        if payload.get("budget_overage") is not None:
            event_payload["budget_overage"] = payload["budget_overage"]
        options = payload.get("transport_options")
        if isinstance(options, list) and options:
            event_payload["transport_options"] = options
        await self._publish_and_persist(ctx, "approval_requested", event_payload)

    async def _resume_existing_decided_gate(
        self, ctx: _RunContext, signal: _ApprovalGateAlreadyResolvedError
    ) -> None:
        """挂起开行遇既有已裁决审批行（幂等防线 —— open_approval 不盲 INSERT）：

        按既有裁决语义收口，不二次挂门：
        - ``approved``/``expired`` ∧ choice ∈ 可续跑值（travel approve|adjust / KB
          四值）→ 重进对应阶段 2 重建链（writer 出票 / KB resume）；
        - ``canceled`` 或 choice==``cancel``（用户 cancel / 超时 cancel）→ canceled
          终态收口（cancel_reason 取 decided_by 语义）；
        - 审计态（shadow/no_hit）或无 choice 的异常组合 = 不变式破坏 → RuntimeError
          上抛，由 `_execute_turn` 收尾兜底置 failed（不永卡 running）。
        重入防死循环：同 turn 续跑中再次命中本信号 → 停手上抛 RuntimeError。
        """
        turn_id = ctx.turn_id
        thread_id = ctx.thread_id
        status = signal.status
        choice = signal.choice
        if status == "canceled" or choice == "cancel":
            reason = "timeout" if signal.decided_by == "timeout" else "user"
            await self._finish_canceled(
                turn_id,
                thread_id,
                reason=reason,
                source_count=ctx.sources_count,
                stages=ctx.stages,
                duration_offset_ms=ctx.awaiting_ms,
                thinking_segments=ctx.thinking_segments,
            )
            self._nudge_thread(thread_id)
            return
        if status not in ("approved", "expired") or not choice:
            raise RuntimeError(
                "既有审批行无法按裁决语义收口（不变式破坏）："
                f"turn_id={turn_id} status={status!r} choice={choice!r}"
            )
        if turn_id in self._gate_redispatch_guards:
            raise RuntimeError(
                "既有审批行续跑重入超限（防死循环）："
                f"turn_id={turn_id} status={status!r} choice={choice!r}"
            )
        self._gate_redispatch_guards.add(turn_id)
        try:
            async with self._session_factory() as session:
                turn_uuid = uuid.UUID(turn_id)
                row = await session.get(Turn, turn_uuid)
                approval = (
                    await session.scalars(
                        select(TurnApproval).where(TurnApproval.turn_id == turn_uuid)
                    )
                ).first()
                if row is None or approval is None:
                    raise RuntimeError(
                        f"既有审批行续跑缺行（turn/approval）：turn_id={turn_id}"
                    )
                if row.status != "running":
                    raise RuntimeError(
                        "既有审批行续跑前置不满足：turn 非 running "
                        f"（turn_id={turn_id} status={row.status!r}）"
                    )
                awaiting_ms = 0
                if approval.responded_at is not None and approval.requested_at is not None:
                    awaiting_ms = max(
                        0,
                        int(
                            (approval.responded_at - approval.requested_at).total_seconds()
                            * 1000
                        ),
                    )
                payload = (
                    dict(approval.gate_payload)
                    if isinstance(approval.gate_payload, Mapping)
                    else {}
                )
                if _resolve_gate_kind(payload) == "trip_approval":
                    if choice not in ("approve", "adjust"):
                        raise RuntimeError(
                            "travel 门既有裁决值不可续跑（不变式破坏）："
                            f"turn_id={turn_id} choice={choice!r}"
                        )
                    await self._resume_trip_approval_turn(
                        row, approval, payload, awaiting_ms=awaiting_ms
                    )
                else:
                    await self._resume_kb_turn(
                        row, approval, payload, awaiting_ms=awaiting_ms
                    )
        finally:
            self._gate_redispatch_guards.discard(turn_id)

    async def _cancel_awaiting_turn(
        self, turn_id: str, thread_id: str, reason: str, ctx: _RunContext
    ) -> None:
        """挂起开行后窗内的 cancel 二次 drain（_finish_awaiting 同款口径——评审
        medium#3）：awaiting 行收尾 canceled+审批/intake 行收口+两帧发布。"""
        async with self._session_factory() as session:
            stmt = (
                update(Turn)
                .where(
                    Turn.id == uuid.UUID(turn_id),
                    Turn.status == AWAITING_APPROVAL_STATUS,
                )
                .values(
                    status="canceled",
                    cancel_reason=reason,
                    finished_at=datetime.now(UTC),
                )
            )
            result = cast(Any, await session.execute(stmt))
            if result.rowcount == 1:
                duration_ms = await self._finalize_cancelled_approval_row(
                    session, uuid.UUID(turn_id)
                )
                # intake 载体行同事务收口（canceled——§1.24 五态含 canceled 关联轮
                # 取消收尾；UNIQUE(turn_id) 行已在档）
                intake_row = (
                    await session.scalars(
                        select(TurnIntake).where(TurnIntake.turn_id == uuid.UUID(turn_id))
                    )
                ).first()
                if intake_row is not None and intake_row.status == "pending":
                    intake_row.status = "canceled"
                    intake_row.resolved_at = datetime.now(UTC)
                await session.commit()
            else:
                await session.rollback()
        if result.rowcount == 1:
            ctx_like = _RunContext(turn_id=turn_id, thread_id=thread_id)
            await self._flush_thinking_segments(ctx_like, ctx.thinking_segments)
            await self._publish_and_persist(
                ctx_like,
                "approval_resolved",
                {"decided_by": "system", "resolved_by": "cancel"},
            )
            await self._publish_and_persist(
                ctx_like,
                "done",
                {
                    "finish": "canceled",
                    "degraded": False,
                    "degraded_reason": None,
                    "duration_ms": duration_ms,
                    "source_count": ctx.sources_count,
                    "usage": {},
                    "cancel_reason": reason,
                },
            )
            self._nudge_thread(thread_id)

    async def _prewrite_awaiting_snapshot(self, ctx: _RunContext) -> None:
        """awaiting usage/timing 快照预写（_finish_awaiting 同款——跨阶段 usage
        回灌/终态 merge_stages 依赖；失败不阻断挂起，阶段 2 零回灌）。"""
        awaiting_timing: dict[str, Any] = {"stages": ctx.stages}
        if ctx.vision_timing:
            awaiting_timing["vision"] = dict(ctx.vision_timing)
        try:
            async with self._session_factory() as session:
                await session.execute(
                    update(Turn)
                    .where(Turn.id == uuid.UUID(ctx.turn_id))
                    .values(
                        usage=ctx.usage_collector.total(),
                        timing=awaiting_timing,
                    )
                )
                await session.commit()
        except Exception as exc:  # noqa: BLE001 —— 快照失败不阻断挂起
            AgentLog(
                message=f"awaiting usage/timing 快照预写失败（阶段 2 零回灌）：{type(exc).__name__}",
                graph="turn_runner",
            ).warning()

    def _travel_approval_timeout_s(self, spec_payload: Mapping[str, Any]) -> int:
        """travel.approval.timeout_s 运行面读取（钉值 600——快照给值优先，畸形
        回落 600；值域钳 30~3600 防 validator 漏网后的极端窗）。"""
        travel = spec_payload.get("travel") if isinstance(spec_payload, Mapping) else None
        approval = travel.get("approval") if isinstance(travel, Mapping) else None
        raw = approval.get("timeout_s") if isinstance(approval, Mapping) else None
        try:
            value = int(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return TRAVEL_APPROVAL_TIMEOUT_S
        return value if 30 <= value <= 3600 else TRAVEL_APPROVAL_TIMEOUT_S

    def _intake_ask_continue_timeout_s(self, spec_payload: Mapping[str, Any]) -> int:
        """travel.intake.ask_continue_timeout_s 运行面读取（缺省 300——OQ-14；畸形
        回落 300；值域钳 30~3600）。"""
        travel = spec_payload.get("travel") if isinstance(spec_payload, Mapping) else None
        intake = travel.get("intake") if isinstance(travel, Mapping) else None
        raw = intake.get("ask_continue_timeout_s") if isinstance(intake, Mapping) else None
        try:
            value = int(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return TRAVEL_INTAKE_ASK_CONTINUE_TIMEOUT_S
        return value if 30 <= value <= 3600 else TRAVEL_INTAKE_ASK_CONTINUE_TIMEOUT_S

    async def _persist_intake_passthrough_row(
        self, ctx: _RunContext, final_state: dict[str, Any]
    ) -> None:
        """travel 轮 intake 审计面（§1.24 passthrough——零缺项直通「不挂起也落一行」，
        §1.20 no_hit 留痕先例）：

        - 判据：brief.complete=True ∧ intent≠non_travel（守门轮非 passthrough 语义）
          ∧ 该轮无既有 turn_intakes 行（挂起/复检回挂轮零重复——UNIQUE(turn_id)）；
        - G3：关闸期 travel 轮结构性不存在（API 边界 400001）——无执行面直通退化
          轮不经本面（direct ainvoke 无 TurnRunner）；passthrough 行 expires_at/
          resolved_at=落行时刻（非挂起即时收口）。
        """
        brief = final_state.get("travel_brief")
        brief = dict(brief) if isinstance(brief, Mapping) else {}
        if not brief.get("complete") or str(brief.get("intent") or "") == "non_travel":
            return
        turn_id = ctx.turn_id
        now = datetime.now(UTC)
        try:
            async with self._session_factory() as session:
                existing = (
                    await session.scalars(
                        select(TurnIntake).where(TurnIntake.turn_id == uuid.UUID(turn_id))
                    )
                ).first()
                if existing is not None:
                    return  # 挂起/复检回挂轮行已在档——零重复
                session.add(
                    TurnIntake(
                        turn_id=uuid.UUID(turn_id),
                        status="passthrough",
                        intent=str(brief.get("intent") or "new_trip"),
                        brief=brief,
                        missing_fields=[],
                        requested_at=now,
                        expires_at=None,
                        resolved_at=now,
                    )
                )
                await session.commit()
        except Exception as exc:  # noqa: BLE001 —— 审计行失败不阻断终态（WARN 留痕）
            AgentLog(
                message=f"intake passthrough 审计行落库失败（不阻断）：{type(exc).__name__}",
                graph="turn_runner",
            ).warning()

    async def _prewrite_intake_brief_row(
        self, turn_id: str, brief: Mapping[str, Any]
    ) -> None:
        """trip_approval 门挂起前的 intake brief 行预写（评审 P2-d——K7「passthrough
        也落一行」的挂门前时机补齐）：

        - 判据：brief.complete=True ∧ intent≠non_travel ∧ 该轮无既有 turn_intakes 行
          （UNIQUE(turn_id)——挂起/复检轮行已在档零重复，_persist_intake_passthrough_row
          同判据）；
        - status=passthrough（intake 门「判了零缺项直通」的审计语义，§1.24——trip 门
          挂起不改变 intake 载体已直通收口的事实）、resolved_at=落行时刻（intake 载体
          于挂门时刻收口——§2.5 已收口投影 resolved_at 契约形态）；
        - 审计/重建面数据：失败不阻断挂起（WARN 留痕，同 _persist_intake_passthrough_row
          口径——崩溃窗口内 approve 重建回落空 brief 诚实降级=现状行为）。
        """
        if not brief.get("complete") or str(brief.get("intent") or "") == "non_travel":
            return
        now = datetime.now(UTC)
        try:
            async with self._session_factory() as session:
                existing = (
                    await session.scalars(
                        select(TurnIntake).where(
                            TurnIntake.turn_id == uuid.UUID(turn_id)
                        )
                    )
                ).first()
                if existing is not None:
                    return  # 挂起/复检回挂轮行已在档——零重复
                session.add(
                    TurnIntake(
                        turn_id=uuid.UUID(turn_id),
                        status="passthrough",
                        intent=str(brief.get("intent") or "new_trip"),
                        brief=_contract_intake_brief(dict(brief)),
                        missing_fields=[],
                        requested_at=now,
                        expires_at=None,
                        resolved_at=now,
                    )
                )
                await session.commit()
        except Exception as exc:  # noqa: BLE001 —— 预写失败不阻断挂起（WARN 留痕）
            AgentLog(
                message=(
                    f"trip 门挂起前 intake brief 行预写失败（不阻断）："
                    f"{type(exc).__name__}"
                ),
                graph="turn_runner",
            ).warning()

    async def _persist_gate_audit_row(
        self,
        ctx: _RunContext,
        final_state: dict[str, Any],
        *,
        row_status: str,
    ) -> None:
        """no_hit / shadow 审批审计行（data-model §1.20「web 直达轮亦落一行（轻量
        无载荷）」+ 六态含 shadow；评审 high#2——no_hit=R28 最坏失效〔KB 有答案却被
        静默跳过〕的事后追查依据；shadow 行承载 hits_summary/previews 供噪声地板
        T 标定〔hitl-OQ-17〕与弹窗率观测）。

        - 轮状态零触碰（web 直达轮照常完成/shadow 轮行为现状）——仅插审计行；
        - **gate_payload=审计形态**（v1.24）：取 `final_state["kb_gate_audit"]`
          （门节点装配的 `{schema_version, form:"audit", mode, gate, verdict,
          subqueries, gate_ms, query_type, noise_floor}`——**为 SSE extra.hitl 判定
          帧的超集**〔判定帧四键之外增 schema_version/form/mode/noise_floor〕，
          审计行自含，替代旧硬编码 None）；缺该键（防御形态）回落 None +
          AgentLog WARN 一次；存量审计行保持 null，不回填；
        - expires_at 仍按 hitl.timeout_s 填（列 NOT NULL，审计行请求/过期时刻=
          落行时刻）；UNIQUE(turn_id) 一轮一行——门轮纠错第二趟不进门（armed
          排除），结构性无重行。
        """
        hitl = (
            ctx.spec_payload.get("hitl")
            if isinstance(ctx.spec_payload, Mapping)
            else None
        )
        hitl = hitl if isinstance(hitl, Mapping) else {}
        timeout_s = hitl.get("timeout_s")
        timeout_s = timeout_s if isinstance(timeout_s, int) and 30 <= timeout_s <= 600 else 120
        now = datetime.now(UTC)
        verdict = str(final_state.get("kb_gate_verdict") or "no_hit")
        previews = final_state.get("kb_gate_previews")
        previews = list(previews) if isinstance(previews, list) else []
        # v1.24 审计形态持久化（门节点装配；审计形态永不进入阶段 2 恢复读取面——
        # _resume 对 form="audit" 载荷防御失败收口）。缺键或非 Mapping 同族防御：
        # gate_payload 回落 null + WARN 一次（P3 两形态合一）
        gate_audit = final_state.get("kb_gate_audit")
        if not isinstance(gate_audit, Mapping):
            AgentLog(
                message=(
                    f"kb_gate 审计行 gate_payload 非审计形态（{row_status}）——"
                    "回落 null（防御形态）"
                ),
                graph="turn_runner",
            ).warning()
        try:
            async with self._session_factory() as session:
                session.add(
                    TurnApproval(
                        turn_id=uuid.UUID(ctx.turn_id),
                        status=row_status,
                        verdict=verdict,
                        hits_summary=final_state.get("kb_gate_subqueries") or [],
                        previews=previews,
                        gate_payload=gate_audit if isinstance(gate_audit, Mapping) else None,
                        requested_at=now,
                        expires_at=now + timedelta(seconds=timeout_s),
                        responded_at=now,
                    )
                )
                await session.commit()
        except Exception as exc:  # noqa: BLE001 —— 审计行失败不拖垮主流程（WARN 留痕）
            AgentLog(
                message=(
                    f"kb_gate 审计行落库失败（{row_status}，不拖垮主流程）："
                    f"{type(exc).__name__}"
                ),
                graph="turn_runner",
            ).warning()

    async def _finish_awaiting(
        self, ctx: _RunContext, final_state: dict[str, Any]
    ) -> None:
        """阶段 1 收口=awaiting 挂起（api.md §2.5 v1.37 awaiting 语义；plan §3.4）。

        - 取消竞态先决（图结束→open_approval 窗口内登记的取消标志）：有标志=取消
          已发生——直接 canceled 收尾（零审批行，尚未落库）；
        - open_approval（一事务两写：turns→awaiting_approval + 审批行 pending，
          data-model §1.20 :650 实施时序注）；rowcount=0（并发取消已收口）→ 零事
          件退出；
        - **落库后发布** approval_requested（先落库后发布不变式同 done——api.md
          §7.2 发送时机「判定并落库后、轮置 awaiting 时」）：verdict/expires_at/
          previews（previews 已由门节点物化 ≤preview_count×≤preview_chars）；
        - **协程释放**：零终态落库（status=awaiting 非终态、finished_at/duration
          不写）、零 done 零 close——SSE 连接保持仅心跳（api.md §2.5 语义③）；
          等待窗计时走 expires_at（审批行），阶段 2 由 resume_turn 独立发起。
        """
        turn_id = ctx.turn_id
        thread_id = ctx.thread_id
        cancel_reason = self._cancel_flags.pop(turn_id, None)
        if cancel_reason is not None:
            await self._finish_canceled(
                turn_id,
                thread_id,
                reason=cancel_reason,
                source_count=ctx.sources_count,
                stages=ctx.stages,
                # B23/REQ-070：已收口段（plan 等）思考链随 canceled 终态落盘
                thinking_segments=ctx.thinking_segments,
            )
            self._nudge_thread(thread_id)
            return
        hitl = (
            ctx.spec_payload.get("hitl")
            if isinstance(ctx.spec_payload, Mapping)
            else None
        )
        hitl = hitl if isinstance(hitl, Mapping) else {}
        timeout_s = hitl.get("timeout_s")
        timeout_s = timeout_s if isinstance(timeout_s, int) and 30 <= timeout_s <= 600 else 120
        verdict = str(final_state.get("kb_gate_verdict") or "has_hit")
        previews = final_state.get("kb_gate_previews")
        previews = list(previews) if isinstance(previews, list) else []
        requested_at = datetime.now(UTC)
        expires_at = requested_at + timedelta(seconds=timeout_s)
        try:
            await self.open_approval(
                turn_id,
                user_id=str(ctx.user_id) if ctx.user_id else "",
                verdict=verdict,
                hits_summary=final_state.get("kb_gate_subqueries") or [],
                previews=previews,
                gate_payload=final_state.get("kb_gate_payload"),
                expires_at=expires_at,
                requested_at=requested_at,
            )
        except RuntimeError:
            # 并发取消已在 open_approval 前把轮收口（running 前置落败）——零事件退出
            AgentLog(
                message="kb_gate awaiting 开行竞态落败（轮已收口）——零事件退出",
                graph="turn_runner",
            ).warning()
            return
        except _ApprovalGateAlreadyResolvedError as exc:
            # 幂等防线命中（同 turn 审批行已存在且非 pending）：不再挂门、不盲 INSERT
            # ——按既有裁决语义收口（续跑阶段 2 / canceled 终态 / 不变式破坏失败）
            await self._resume_existing_decided_gate(ctx, exc)
            return
        # 评审 medium#3/F3：提交窗内到达的 cancel 二次 drain——首次 pop 之后、
        # open_approval 条件 UPDATE 提交之前登记的标志（cancel 端点见 running 态走
        # 登记路径）在 awaiting 后无人消费，会被 resume 入口 pop 误收口已裁决轮
        # （审批行 approved 与轮 canceled 面不一致）。此处统一收口：与 §2.7 awaiting
        # 分支同语义（审批行 canceled+轮 canceled+两帧），且**先于 usage/timing 快照
        # 预写与 approval_requested 发布**——挂起从未对用户生效则零挂起事件。
        late_cancel = self._cancel_flags.pop(turn_id, None)
        if late_cancel is not None:
            async with self._session_factory() as session:
                stmt = (
                    update(Turn)
                    .where(
                        Turn.id == uuid.UUID(turn_id),
                        Turn.status == AWAITING_APPROVAL_STATUS,
                    )
                    .values(
                        status="canceled",
                        cancel_reason=late_cancel,
                        finished_at=datetime.now(UTC),
                    )
                )
                result = cast(Any, await session.execute(stmt))
                if result.rowcount == 1:
                    duration_ms = await self._finalize_cancelled_approval_row(
                        session, uuid.UUID(turn_id)
                    )
                    await session.commit()
                else:
                    await session.rollback()
            if result.rowcount == 1:
                ctx_like = _RunContext(turn_id=turn_id, thread_id=thread_id)
                # B23/REQ-070：阶段 1 已收口段（plan 等）思考链随收口 flush（恒早于 done）
                await self._flush_thinking_segments(ctx_like, ctx.thinking_segments)
                await self._publish_and_persist(
                    ctx_like,
                    "approval_resolved",
                    {"decided_by": "system", "resolved_by": "cancel"},
                )
                await self._publish_and_persist(
                    ctx_like,
                    "done",
                    {
                        "finish": "canceled",
                        "degraded": False,
                        "degraded_reason": None,
                        "duration_ms": duration_ms,
                        "source_count": ctx.sources_count,
                        "usage": {},
                        "cancel_reason": late_cancel,
                    },
                )
                self._nudge_thread(thread_id)
            return
        # awaiting 快照预写（评审 medium#3/#4b）：usage=阶段 1 累计〔阶段 2
        # restore_totals 回灌——跨阶段合计〕；timing=阶段 1 段〔含 rewrite done
        # extra.hitl 判定帧——阶段 2 终态 merge_stages 保留追加，回看时间线一致；
        # timing 为 turns 列物化副本，turn_events 仍为准源——data-model §2 口径〕
        # M4 批次 3（F3）：附图轮并入 vision 键（三键载体）——阶段 2 恢复自
        # turns.timing.vision 重建 vision_extra，REST §2.5 vision 键照常自本列重建
        awaiting_timing: dict[str, Any] = {"stages": ctx.stages}
        if ctx.vision_timing:
            awaiting_timing["vision"] = dict(ctx.vision_timing)
        try:
            async with self._session_factory() as session:
                await session.execute(
                    update(Turn)
                    .where(Turn.id == uuid.UUID(turn_id))
                    .values(
                        usage=ctx.usage_collector.total(),
                        timing=awaiting_timing,
                    )
                )
                await session.commit()
        except Exception as exc:  # noqa: BLE001 —— 快照失败不阻断挂起（阶段 2 零回灌）
            AgentLog(
                message=f"awaiting usage/timing 快照预写失败（阶段 2 零回灌）：{type(exc).__name__}",
                graph="turn_runner",
            ).warning()
        # B23/REQ-070（v1.52）：阶段 1 已收口段思考链在挂起前 flush——阶段 2 以新 ctx
        # 执行（_execute_turn 独立上下文），此处不落盘则该段思考链永久丢失；聚合帧
        # 仍满足「晚于同段全部 delta、早于轮终态 done」不变量（阶段 2 终态前再 flush 其段）。
        await self._flush_thinking_aggregates(ctx)
        await self._publish_and_persist(
            ctx,
            "approval_requested",
            {
                "verdict": verdict,
                "expires_at": expires_at.isoformat(),
                "previews": previews,
            },
        )

    async def resume_turn(self, turn_id: str) -> dict[str, Any] | None:
        """阶段 2 恢复入口（plan §3.4——裁决/超时收口后由 REST 端点与超时扫描调；
        批次 5 起**双载体分派**，签名不变——钉定书 §四.6）。

        - **intake 载体分派**（先于审批行判读——二载体互斥）：turn_intakes 行
          answered/assisted ∧ turn running（submit 复检走 resume_intake、扫描
          timeout_assist 走本入口）→ intake 复检 resume（timeout_assist=True——
          本入口只被扫描器对 intake 行调用，submit 路径走 resume_intake 显式 False）；
        - **审批载体分派**：审批行 approved/expired 带 gate_payload；**R30 kind/
          schema_version 分派表**（K5）：v1 无 kind→KB 形态既有路径逐字节；v2+
          kind=trip_approval→travel 重建链；未知组合→_fail_resumed_payload
          （500001「读不懂不猜」）；不满足（重复 resume/竞态）→ None 零副作用退出；
        - awaiting_ms=审批行 responded_at−requested_at（终态 duration 扣除注入）；
        - 阶段 2 = `_execute_turn(turn, resume=...)`：独立完整包络（asyncio.timeout
          与 TurnDeadline 重建）、首 stage 归属按 api.md §7.2:845、kb_only 候选注入
          （约束④）。
        """
        turn_uuid = _uuid_or_404(turn_id, "turn")
        async with self._session_factory() as session:
            row = await session.get(Turn, turn_uuid)
            approval = (
                await session.scalars(
                    select(TurnApproval).where(TurnApproval.turn_id == turn_uuid)
                )
            ).first()
            intake_row = (
                await session.scalars(
                    select(TurnIntake).where(TurnIntake.turn_id == turn_uuid)
                )
            ).first()
            if row is None or row.status != "running":
                return None  # 重复 resume / 竞态收口——零副作用退出
            # ── intake 载体分派（OQ-14 timeout_assist 扫描臂）──
            if (
                approval is None
                and intake_row is not None
                and intake_row.status in ("answered", "assisted")
            ):
                registry_fields = await self._intake_registry_fields(
                    session, turn_uuid
                )
                await self._execute_turn(
                    row,
                    resume={
                        "intake_resume": {
                            "brief": dict(intake_row.brief or {}),
                            "registry_fields": registry_fields,
                            # 本入口对 intake 行只被扫描器调用（submit 路径走
                            # resume_intake）——timeout_assist 臂=超时兜底语义
                            "timeout_assist": True,
                        }
                    },
                )
                return {"turn_id": turn_id, "status": "running"}
            if (
                approval is None
                or approval.status not in ("approved", "expired")
                or approval.gate_payload is None
            ):
                return None  # 重复 resume / 竞态收口——零副作用退出
            # awaiting_ms 先于 R30 判读计算（评审 medium#2：_fail_resumed_payload
            # 同样扣除 awaiting 时长——终态口径不限 completed）
            awaiting_ms = 0
            if approval.responded_at is not None and approval.requested_at is not None:
                awaiting_ms = max(
                    0,
                    int(
                        (approval.responded_at - approval.requested_at).total_seconds()
                        * 1000
                    ),
                )
            # 评审遗留②（批次 5 清偿）：JSONB 非法形状（手工写行/脏数据 list·标量
            # ——Mapping 之外一切形状）与版本不符同族，R30「读不懂的载荷不猜」：
            # 轮 failed + 明确 error，不在 dict() 转换处裸抛（原实现在版本判读前
            # dict(list) 可抛 ValueError/TypeError，绕过 failed 收口面变 500 噪音）
            if not isinstance(approval.gate_payload, Mapping):
                await self._fail_resumed_payload(
                    turn_id, str(row.thread_id), duration_offset_ms=awaiting_ms
                )
                return {"turn_id": turn_id, "status": "failed"}
            payload = dict(approval.gate_payload)
            # R30 kind/schema_version 分派表（K5 批次 5 实现缝）：v1 KB 形态既有
            # 路径逐字节（audit 审计形态防御臂保留）；v2 trip_approval→travel 重建
            # 链；未知组合→_fail_resumed_payload（读不懂不猜 R30）
            classification = _classify_resume_payload(payload)
            if classification == "kb":
                return await self._resume_kb_turn(
                    row, approval, payload, awaiting_ms=awaiting_ms
                )
            if classification == "trip_approval":
                return await self._resume_trip_approval_turn(
                    row, approval, payload, awaiting_ms=awaiting_ms
                )
            await self._fail_resumed_payload(
                turn_id, str(row.thread_id), duration_offset_ms=awaiting_ms
            )
            return {"turn_id": turn_id, "status": "failed"}

    async def _resume_kb_turn(
        self, row: Any, approval: Any, payload: dict[str, Any], *, awaiting_ms: int
    ) -> dict[str, Any] | None:
        """B22 KB 形态阶段 2（原 resume_turn 主干逐字节迁移——G3 套件零改动承载面）。"""
        choice = approval.choice or APPROVAL_TIMEOUT_CHOICE
        # M4 批次 3（F3）：阶段 2 恢复跳过 planner、不发 stage(plan,done)——
        # vision 观测载体自 turns.timing.vision / turn_images 行重建（阶段 1
        # awaiting 收口快照已落 vision 键；兜底仅对 vision_note 已落库轮生效
        # ——评审 F-A，disabled/失败/过滤命中轮零键=G3）
        async with self._session_factory() as session:
            timing = row.timing if isinstance(row.timing, dict) else {}
            vision_extra = (
                dict(timing["vision"]) if isinstance(timing.get("vision"), dict) else None
            )
            if vision_extra is None:
                # 评审 F-A：兜底仅对**真转写成功轮**（vision_note 已落库——与 F4
                # 零重复调用守卫同源判据）重建三键；disabled/转写失败/过滤命中轮
                # vision_note 恒空 → 零键（api.md:301「转写失败轮零键」+ 规格 §4.5）。
                # 不得以 turn_images 行计数伪造 `{image_count:N, note_chars:0, ms:0}`
                # 幻影载体（F18 缺省 enabled=false 的默认配置即可达）。
                stored_note = str(getattr(row, "vision_note", None) or "")
                if stored_note:
                    image_count = (
                        await session.scalar(
                            select(func.count())
                            .select_from(TurnImage)
                            .where(TurnImage.turn_id == row.id)
                        )
                    )
                    if image_count:
                        vision_extra = {
                            "image_count": int(image_count),
                            "note_chars": len(stored_note),
                            "ms": 0,
                        }
        await self._execute_turn(
            row,
            resume={
                "approval_choice": choice,
                # 评审 F1/F4（api.md §2.13）：note 进阶段 2 载荷——synthesis 用户角色
                "note": approval.note,
                "gate_payload": payload,
                "awaiting_ms": awaiting_ms,
                # 跨阶段 usage 回灌（评审 medium#3）：阶段 1 awaiting 收口预写快照
                "usage_prior": dict(row.usage) if isinstance(row.usage, Mapping) else {},
                # M4 批次 3（F3）：恢复轮 vision 观测载体重建（并入恢复后首个 done
                # 帧的 diagnostics 载体面——api.md §7.2 v1.48 diagnostics 可选键形态；
                # 恢复轮不发 plan done 帧，stage extra.vision 载体结构性缺席）
                "vision_extra": vision_extra,
            },
        )
        return {"turn_id": str(row.id), "status": "running"}

    async def _resume_trip_approval_turn(
        self, row: Any, approval: Any, payload: dict[str, Any], *, awaiting_ms: int
    ) -> dict[str, Any] | None:
        """trip_approval 门阶段 2（批次 5——钉定书 §四.6 重建链）：

        ``turns.travel_domain_cards``（map→list，K9）+ ``turn_intakes.brief`` +
        gate_payload（conflicts/selection）→ ``_assemble_plan`` 确定性重装配
        （批次 4 B4-07 零 LLM 先例）→ `_execute_turn(resume={approval_choice,
        selection, note, gate_payload, awaiting_ms, usage_prior, trip_rebuild})`。

        cancel/timeout 收口轮不恢复（choice∉{approve,adjust}→None——轮已终态，
        resume_turn 零副作用退出）。"""
        choice = str(approval.choice or "")
        if choice not in ("approve", "adjust"):
            return None  # cancel（用户/超时收口）——轮已终态，不恢复
        turn_uuid = row.id
        async with self._session_factory() as session:
            intake_row = (
                await session.scalars(
                    select(TurnIntake).where(TurnIntake.turn_id == turn_uuid)
                )
            ).first()
        cards_map = getattr(row, "travel_domain_cards", None)
        cards = domain_cards_map_to_list(cards_map)
        brief = dict(intake_row.brief) if intake_row is not None and isinstance(intake_row.brief, Mapping) else {}
        # 确定性重装配（零 LLM——B4-07 先例；装配失败=plan 缺席诚实降级，writer
        # 兜底渲染承担，不置 failed）
        try:
            plan_dump, _plan_errors = _assemble_plan(cards, brief, str(row.query))
        except Exception as exc:  # noqa: BLE001 —— 装配异常非终止：plan 诚实缺席
            AgentLog(
                message=(
                    "trip_approval 重建链 TripPlan 装配失败（plan 诚实缺席）："
                    f"{type(exc).__name__}"
                ),
                graph="turn_runner",
            ).warning()
            plan_dump = None
        await self._execute_turn(
            row,
            resume={
                "approval_choice": choice,
                "selection": payload.get("selection"),
                "note": approval.note,
                "gate_payload": payload,
                "awaiting_ms": awaiting_ms,
                "usage_prior": dict(row.usage) if isinstance(row.usage, Mapping) else {},
                "trip_rebuild": {
                    "cards": cards,
                    "brief": brief,
                    "plan": plan_dump if isinstance(plan_dump, dict) else {},
                    "conflicts": list(payload.get("conflicts") or []),
                },
            },
        )
        return {"turn_id": str(row.id), "status": "running"}

    async def _intake_registry_fields(
        self, session: Any, turn_uuid: uuid.UUID
    ) -> list[dict[str, Any]]:
        """挂起时注册表快照取面（K10 热更不回改在途表单）：intake_requested 落库
        事件（seq 首见=挂起时刻载荷）fields[] 条目即挂起代次注册表全文；事件缺席
        （防御）→ 当次 spec 快照注册表（fail-open 与 G3 同向）。"""
        event_row = (
            await session.scalars(
                select(TurnEvent)
                .where(
                    TurnEvent.turn_id == turn_uuid,
                    TurnEvent.event_type == "intake_requested",
                )
                .order_by(TurnEvent.seq.desc())
            )
        ).first()
        if event_row is not None and isinstance(event_row.payload, Mapping):
            fields = event_row.payload.get("fields")
            if isinstance(fields, list) and fields:
                return [
                    {"key": str(entry.get("key")), "tier": int(entry.get("tier") or 3)}
                    for entry in fields
                    if isinstance(entry, Mapping) and entry.get("key")
                ]
        try:
            registry, _rules, _floor = resolve_intake_config(self._capture_spec_payload())
            return [
                {"key": str(entry.get("key")), "tier": int(entry.get("tier") or 3)}
                for entry in registry
            ]
        except Exception:  # noqa: BLE001 —— 快照不可用防御（空面=复检回落当前注册表）
            return []

    async def _fail_resumed_payload(
        self, turn_id: str, thread_id: str, *, duration_offset_ms: int = 0
    ) -> None:
        """R30 收口：版本不符的轮置 failed + 明确 error（api.md §2.13「不猜」；
        data-model §1.20/R30）——零内容形态（error 后直接关闭、无 done，§7.1
        v1.10 例外条；failed 终态经 §2.5 对账）。duration_offset_ms=awaiting
        时长（评审 medium#2：扣除口径不限 completed）。"""
        message = "审批载荷版本不符，请重新提问"
        outcome = await self._persist_terminal(
            turn_id,
            status="failed",
            error={"code": "500001", "message": message, "stage_key": "search"},
            duration_offset_ms=duration_offset_ms,
        )
        if outcome is None:
            return  # 终态竞态落败：零事件退出
        ctx_like = _RunContext(turn_id=turn_id, thread_id=thread_id)
        await self._publish_and_persist(
            ctx_like,
            "error",
            {"code": "500001", "message": message, "stage_key": "search"},
        )
        await self._bus.close_channel(turn_id)

    # ---- regenerate（api.md §2.12 v1.19 / REQ-063：degraded|failed-with-sources 仅重生成）----

    async def regenerate_turn(
        self,
        turn_id: str,
        *,
        user_id: str,
        intake_overrides: Mapping[str, Any] | None = None,
    ) -> dict[str, str]:
        """regenerate 请求面：归属校验（404001）+ 前置裁决 + 条件推进 + 通道重开。

        批次 5 travel 分支（api.md §2.12 v1.66——钉定书 §四.5/K3）：**分支判据=
        「键出现」**——`is None` 判别：缺省 None=既有 fast/deep 路径**逐字节不动**
        （G3：四前置+条件 UPDATE 现行判据保留）；非 None（**含空对象 {}**）=travel
        分支：前置 `mode=travel ∧ status∈{completed,degraded,failed} ∧ 同线程无
        其他进行中/排队轮`，任一不满足→409006 单码（TurnNotRegenerableException
        409006 族——api.md:444「fast/deep 轮带键同落本码」零新错误码）；
        intake_overrides 非 Mapping→400001。overrides 传递=**行载体单一事实源**：
        推进成功时 UPDATE 既有 `turn_intakes.overrides` 列（提交值原样留痕——
        UNIQUE(turn_id) 禁 INSERT）；D1 组合判据种子（failed∧域卡在档→只重派缺失域；
        completed/degraded→四域全量重跑）随推进登记进程内 seed（_hitl_overrides
        同款先例——重启丢=回落全量重规划 fail-safe）。

        fast/deep 分支（既有口径逐字）：
        - 归属：id+user 双条件（不存在/越权/非法 UUID 一律 404001，不泄漏存在性）；
        - 前置（全满足才 200，任一不满足 `409006`，§2.12 v1.28）：`status ∈
          {degraded, failed}`、`mode ∈ {fast, deep}`、sources 非空（显式校验）；
        - **线程行锁串行化**：进会话后 `select(Thread).with_for_update()`（锁序
          Thread→Turn 一致）再查活跃轮；
        - **条件 UPDATE 防双击**：并发双击落败方 rowcount=0 → 409006；推进同时清
          `error`/`degraded_reason`/`finished_at` 并刷 started_at；
        - **通道重开先于响应**（§7.1 regenerate 注）。
        """
        try:
            turn_uuid = uuid.UUID(turn_id)
            user_uuid = uuid.UUID(user_id)
        except ValueError as exc:
            raise NotFoundException(
                "轮次不存在", detail=f"非法 turn/user id：{turn_id!r}"
            ) from exc
        # ── travel 分支（intake_overrides 键出现——显式分叉并列，K3）──
        if intake_overrides is not None:
            if not isinstance(intake_overrides, Mapping):
                raise BadRequestException(
                    "intake_overrides 形态非法",
                    detail="intake_overrides 须为 object（api.md §2.12 travel 分支 400001）",
                )
            async with self._session_factory() as session:
                row = (
                    await session.execute(
                        select(Turn.id, Turn.thread_id, Turn.status, Turn.mode).where(
                            Turn.id == turn_uuid, Turn.user_id == user_uuid
                        )
                    )
                ).first()
                if row is None:
                    raise NotFoundException(
                        "轮次不存在",
                        detail=f"turn_id={turn_id} 不存在或不属于当前用户",
                    )
                if not is_travel_mode(str(row.mode)):
                    raise TurnNotRegenerableException(
                        "轮次不支持重新生成",
                        detail=(
                            f"turn {turn_id} mode={row.mode} ∉ travel（intake_overrides"
                            " 键出现即入 travel 分支——fast/deep 轮带键同落 409006，"
                            "api.md:444）"
                        ),
                    )
                pre_status = str(row.status)
                if pre_status not in ("completed", "degraded", "failed"):
                    raise TurnNotRegenerableException(
                        "轮次不支持重新生成",
                        detail=(
                            f"turn {turn_id} status={pre_status} ∉ {{completed, degraded,"
                            " failed}}（travel 分支前置——api.md §2.12 v1.66）"
                        ),
                    )
                # 线程级单轮不变式（先锁 Thread 行再查活跃轮——与 fast/deep 分支
                # 同型锁序 Thread→Turn）
                await session.execute(
                    select(Thread).where(Thread.id == row.thread_id).with_for_update()
                )
                busy_turn = (
                    await session.execute(
                        select(Turn.id)
                        .where(
                            Turn.thread_id == row.thread_id,
                            Turn.id != turn_uuid,
                            Turn.status.in_([*ACTIVE_STATUSES, QUEUED_STATUS]),
                        )
                        .limit(1)
                    )
                ).first()
                if busy_turn is not None:
                    raise TurnNotRegenerableException(
                        "轮次不支持重新生成",
                        detail=(
                            f"thread {row.thread_id} 另有进行中/排队轮 {busy_turn[0]}"
                            "（每线程同时一轮——待其终态后重试）"
                        ),
                    )
                # overrides 键域校验（评审 P2-h——data-model §1.24「fields 键集合=
                # 注册表适用子集」不变式的第二道：与 submit_intake 同面复用
                # _validate_intake_payload，域外键/值类型非法一律 400001）。**校验在
                # 条件 UPDATE 前置**——异常即会话未提交零半开态；键域按该轮挂起代次
                # 快照（_intake_snapshot——intake_requested 事件 fields[] 键集）。快照
                # 供料不可用（AssetCenter 未启动/事件缺席双回落失败）→ fail-open 跳过
                # 键域校验（与 collect「spec 快照不可用=缺省灰度态」同向），仅做值归一
                try:
                    key_domain, _overrides_registry = await self._intake_snapshot(
                        session, turn_uuid
                    )
                    normalized_overrides, _ = _validate_intake_payload(
                        answers=dict(intake_overrides),
                        assist_fields=[],
                        key_domain=key_domain,
                    )
                except Exception as exc:  # noqa: BLE001
                    if isinstance(exc, BadRequestException):
                        raise  # 校验面 400001 原样上抛（键域在档时正常执法）
                    AgentLog(
                        message=(
                            f"regenerate overrides 键域快照不可用（fail-open 跳过校验）："
                            f"{type(exc).__name__}"
                        ),
                        graph="turn_runner",
                    ).warning()
                    normalized_overrides = {
                        str(k): _normalize_intake_value(v)
                        for k, v in dict(intake_overrides).items()
                    }
                stmt = (
                    update(Turn)
                    .where(
                        Turn.id == turn_uuid,
                        Turn.user_id == user_uuid,
                        Turn.mode == "travel",
                        Turn.status.in_(("completed", "degraded", "failed")),
                        ~select(Turn.id)
                        .where(
                            Turn.thread_id == row.thread_id,
                            Turn.id != turn_uuid,
                            Turn.status.in_([*ACTIVE_STATUSES, QUEUED_STATUS]),
                        )
                        .exists(),
                    )
                    .values(
                        status="running",
                        started_at=datetime.now(UTC),
                        finished_at=None,
                        error=None,
                        degraded_reason=None,
                    )
                )
                result = cast(Any, await session.execute(stmt))
                if result.rowcount == 0:
                    raise TurnNotRegenerableException(
                        "轮次不支持重新生成",
                        detail=f"turn {turn_id} 条件推进落败（并发 regenerate 或状态已变化）",
                    )
                # overrides 行载体单一事实源（K7——UNIQUE(turn_id) 禁 INSERT：
                # UPDATE 既有行 overrides 列；行缺失（passthrough 行缺失防御形态）
                # WARN 跳过留痕）
                intake_row = (
                    await session.scalars(
                        select(TurnIntake).where(TurnIntake.turn_id == turn_uuid)
                    )
                ).first()
                if intake_row is not None:
                    intake_row.overrides = dict(normalized_overrides)
                else:
                    AgentLog(
                        message=(
                            f"travel regenerate overrides 留痕跳过（turn_intakes 行缺席）："
                            f"turn={turn_id}"
                        ),
                        graph="turn_runner",
                    ).warning()
                # D1 组合判据种子：failed ∧ 域卡在档 → 只重派缺失域（进程中断恢复
                # 形态）；completed/degraded → 全量重跑不注入（附 D1 建议钉法）
                if pre_status == "failed":
                    cards_row = await session.scalar(
                        select(Turn.travel_domain_cards).where(Turn.id == turn_uuid)
                    )
                    if isinstance(cards_row, Mapping) and cards_row:
                        self._travel_replan_failed_seeds.add(turn_id)
                await session.commit()
        self._bus.reopen_channel(turn_id)
        # travel 分支推进成功在此返回（通道重开先于响应同款）；fast/deep 分支下行
        # 既有路径逐字节（G3）
        if intake_overrides is not None:
            return {"turn_id": turn_id, "status": "running"}
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(Turn.id, Turn.thread_id, Turn.status, Turn.mode).where(
                        Turn.id == turn_uuid, Turn.user_id == user_uuid
                    )
                )
            ).first()
            if row is None:
                raise NotFoundException(
                    "轮次不存在",
                    detail=f"turn_id={turn_id} 不存在或不属于当前用户",
                )
            has_sources = (
                await session.scalars(
                    select(Source.id).where(Source.turn_id == turn_uuid).limit(1)
                )
            ).first() is not None
            if (
                row.status not in REGENERABLE_STATUSES
                or row.mode not in REGENERABLE_MODES
                or not has_sources
            ):
                raise TurnNotRegenerableException(
                    "轮次不支持重新生成",
                    detail=(
                        f"turn {turn_id} status={row.status} mode={row.mode} "
                        f"has_sources={has_sources}"
                        "（前置：degraded/failed + fast/deep + 有来源，§2.12 v1.28）"
                    ),
                )
            # 线程级单轮不变式（api.md §0「每线程同时一轮」）：同线程另有进行中/排队轮时
            # regenerate 不得把本轮再置 running——否则两轮并行破坏调度不变式。归 409006
            # 语义族（「不支持重新生成」）以保持 §2.12 错误面零扩展（见交付说明的契约
            # 缺口注记：§2.12 前置列表未列本条件，属不变式兜底）。
            # **先锁 Thread 行再查活跃轮**（同 resolve_conflict_on_submit 的 FOR UPDATE
            # 串行化，锁序 Thread→Turn 一致无死锁）：READ COMMITTED 下并发 ask 未提交的
            # running 轮对普通 SELECT 不可见——不锁则「预检看不到 + UPDATE 的 NOT EXISTS
            # 也看不到」双双漏判，同线程两轮并行（双份 LLM 成本）。锁串行后：ask 先持锁
            # → 本方法阻塞至其提交后读到 running；本方法先持锁 → ask 的 resolve 阻塞至
            # 提交后读到本轮的 running（其决策矩阵拒绝/排队，语义自洽）。
            await session.execute(
                select(Thread).where(Thread.id == row.thread_id).with_for_update()
            )
            busy_turn = (
                await session.execute(
                    select(Turn.id)
                    .where(
                        Turn.thread_id == row.thread_id,
                        Turn.id != turn_uuid,
                        Turn.status.in_([*ACTIVE_STATUSES, QUEUED_STATUS]),
                    )
                    .limit(1)
                )
            ).first()
            if busy_turn is not None:
                raise TurnNotRegenerableException(
                    "轮次不支持重新生成",
                    detail=(
                        f"thread {row.thread_id} 另有进行中/排队轮 {busy_turn[0]}"
                        "（每线程同时一轮——待其终态后重试）"
                    ),
                )
            stmt = (
                update(Turn)
                .where(
                    Turn.id == turn_uuid,
                    Turn.user_id == user_uuid,
                    Turn.mode.in_(REGENERABLE_MODES),
                    Turn.status.in_(REGENERABLE_STATUSES),
                    select(Source.id).where(Source.turn_id == turn_uuid).exists(),
                    # 线程级单轮不变式（并发面兜底：预检与推进之间他轮已被推进）
                    ~select(Turn.id)
                    .where(
                        Turn.thread_id == row.thread_id,
                        Turn.id != turn_uuid,
                        Turn.status.in_([*ACTIVE_STATUSES, QUEUED_STATUS]),
                    )
                    .exists(),
                )
                .values(
                    status="running",
                    started_at=datetime.now(UTC),
                    # 重新进入 running：旧终态时刻作废（否则 running 期呈现上一轮
                    # finished_at；duration_ms 仍按 §2.12 不覆写口径保留）
                    finished_at=None,
                    error=None,
                    degraded_reason=None,
                )
            )
            # UPDATE 的 CursorResult 面（rowcount 判定条件推进成败）；async session
            # 的 execute 静态类型为 Result[Any]，运行期实为 CursorResult
            result = cast(Any, await session.execute(stmt))
            if result.rowcount == 0:
                # 并发双击 / 状态在预检后变化：条件推进落败即同码（§2.12 决策 13）
                raise TurnNotRegenerableException(
                    "轮次不支持重新生成",
                    detail=f"turn {turn_id} 条件推进落败（并发 regenerate 或状态已变化）",
                )
            await session.commit()
        self._bus.reopen_channel(turn_id)
        return {"turn_id": turn_id, "status": "running"}

    async def execute_regenerate(self, turn_id: str) -> None:
        """regenerate 执行体（BackgroundTask 入口）：微图只重跑终段，同通道续推。

        fast=synthesis 微图（口径不变零回退）；deep=deep_regenerate 微图
        （重放起点=write——不重跑 planner/research/reflect，§2.12 v1.28）。

        - 输入重建（不重新检索，§2.12）：`query/query_lang/chat_model_key` 读 turns 列；
          fast `fused` 自 sources 行重建（url/title/snippet/score）；deep
          `collected_sources` 自 sources 行重建（ref_no 账本，[n] 映射稳定）；
          `search_strategy` 自 turn_events 的 `stage(rewrite,done).extra.strategy`
          （缺省 web）；`answerable_from_knowledge` 缺省 false（保守）；
          `spec/mapping` 捕获**当次新快照**（「重新生成」用热更后的提示词/模型映射）；
        - 事件面：custom(stage)+messages(token/thinking) 走既有翻译器；updates 仅用于
          取终段最终 `answer_md`（不发布——事件面与常规轮零差异）；
        - 终态：成功 → completed（stages 追加 write 段、duration_ms 不覆写、清旧
          error）；再失败 → **兜底产出收束**（v1.59 增量 A：synthesis 节点产 digest/partial
          → done(finish=degraded, degraded_reason=null)，零 error；regenerate 轮恒有
          sources 故 500101 不可达——deep 分支经 errors 兜底标记分流同构收束
          §7.4:946）/ 500301/500001 仍有防御分支；取消 → canceled（merge stages）；
        - 竞态：推进后被取消/删除（status≠running）→ 零事件退出（canceled 已由
          cancel_turn 收口）。
        - **加载段同在异常收口面**（评审 P3）：`_load_turn` 的 DB 瞬断若在 try 外会
          让轮永卡 running（只剩进程重启孤儿清理）——挪入 try 后统一走
          `_finish_regenerate_failure`（失败收束内对 None 行做一次重载重试）。
        """
        turn: Any = None
        ctx: _RunContext | None = None
        try:
            turn = await self._load_turn(turn_id)
            if turn is None or str(turn.status) != "running":
                return
            if is_travel_mode(str(turn.mode)):
                # travel 分支（api.md §2.12 v1.66——同轮全量重规划，§7.4:1454
                # stage(intake,running) 起）：非 fast/deep 微图重放——走 _execute_turn
                # 完整包络（resume={"travel_replan"}：不重复注入 HumanMessage
                # 〔checkpointer 通道首轮已有〕、节点复检自持首 stage 配对帧）。
                # brief 合并=行内 overrides×brief（通道 A 快照单一事实源）；D1 种子
                # 在场（failed∧域卡在档）→ 注入域卡只重派缺失域。
                await self._execute_turn(turn, resume={"travel_replan": True})
                self._travel_replan_failed_seeds.discard(turn_id)
                return
            ctx = await self._build_regenerate_context(turn)
            await self._run_regenerate_graph(turn, ctx)
        except TimeoutError as exc:
            await self._finish_regenerate_failure(
                turn_id, turn, ctx, code="500301", message="轮次执行超时，请稍后重试",
                exc=exc, degraded_reason="timeout",
            )
        except SynthesisFallback as exc:
            # regenerate 继承兜底（v1.59 增量 A）：微图复用同一 synthesis 节点，再失败
            # 也走兜底产出（regenerate 轮恒有 sources → 500101 在本路径不可达）。
            if ctx is None:  # 组装段异常形态防御：ctx 未建成时回落最小 ctx（不重跑组装）
                turn = await self._reload_turn_for_failure(turn_id, turn)
                if turn is None:
                    return
                ctx = _RunContext(
                    turn_id=str(turn.id),
                    thread_id=str(turn.thread_id),
                    user_id=turn.user_id,
                    mode=str(turn.mode),
                    query=str(turn.query),
                    query_lang=str(turn.query_lang or "en"),
                    regenerate=True,
                )
                ctx.sources_count = await self._count_sources(str(turn.id))
            await self._finish_synthesis_fallback(ctx, exc)
        except SynthesisError as exc:
            # 防御路径（节点契约：fused 非空即兜底，SynthesisError 仅零源——regenerate
            # 恒有 sources 故实际不可达）；保留既有失败收束语义，message 随 500101 收窄同步。
            await self._finish_regenerate_failure(
                turn_id, turn, ctx, code="500101", message="综合生成失败，请稍后重试",
                exc=exc, degraded_reason=None,
            )
        except TurnCanceledSignal as exc:
            turn = await self._reload_turn_for_failure(turn_id, turn)
            if turn is None:
                return
            await self._finish_canceled(
                turn_id,
                str(turn.thread_id),
                reason=exc.reason,
                source_count=await self._count_sources(turn_id),
                stages=ctx.stages if ctx is not None else None,
                merge_stages=True,
                thinking_segments=ctx.thinking_segments if ctx is not None else None,
            )
            self._nudge_thread(str(turn.thread_id))
        except Exception as exc:  # noqa: BLE001 —— 组装/执行面兜底：不永卡 running
            await self._finish_regenerate_failure(
                turn_id, turn, ctx, code="500001", message="内部错误", exc=exc,
                degraded_reason=None,
            )

    async def _run_regenerate_graph(self, turn: Any, ctx: _RunContext) -> None:
        """微图 astream 消费：翻译器复用 + 终态收尾（success / canceled）。

        **deep 分支（api.md §2.12 v1.28 / §7.4 深度 regenerate 形态）**：微图换
        deep_regenerate（START→writer→finalize|fallback_done），初始 state 走
        DeepState 子集（collected_sources=ref_no 账本重建；outline/subagent_reports
        缺省空——writer 以 sources 元数据自组织分节）；轮级超时读 spec.deep 节；
        messages 门控走 regenerate 专用 writer 判据（微图直跑零段 namespace）。
        writer 兜底轮（errors 标记，D2 兜底不置 degraded）→ 兜底产出收束
        （_finish_synthesis_fallback——§7.4:946 再失败形态对 deep 同构适用）。
        """
        turn_id = ctx.turn_id
        thread_id = ctx.thread_id
        mode = ctx.mode
        timeout_s = self._turn_timeout_s(ctx.spec_payload, mode)
        cancel_reason = self._cancel_flags.pop(turn_id, None)
        if cancel_reason is not None:  # 推进后、开跑前已取消
            await self._finish_canceled(
                turn_id, thread_id, reason=cancel_reason,
                source_count=ctx.sources_count, merge_stages=True,
                thinking_segments=ctx.thinking_segments,
            )
            self._nudge_thread(thread_id)
            return
        chat_model_key, _ = resolve_chat_model(
            str(turn.chat_model_key), ctx.mapping_payload
        )
        if is_deep_mode(mode):
            initial_state: dict[str, Any] = {
                "turn_id": turn_id,
                "thread_id": thread_id,
                "user_id": str(turn.user_id),
                "mode": "deep",
                "query": ctx.query,
                "chat_model_key": chat_model_key,
                # P2-5（批次 2b §11 清偿，MQ-2 收尾）：`"history": []` 死键删除——
                # history/history_recall 两键已随批次 2a ADR-M3 下线（FastState/
                # DeepState 无该键，写入即被状态投影丢弃）；不重跑 planner 的语义由
                # 微图拓扑本身承载（START→writer，指代消解不适用——query 原样撰写）。
                "query_lang": ctx.query_lang,
                "spec": dict(ctx.spec_payload),
                "images": [],
                # M4 批次 3（REQ-025）：附图转写成品块读回（零重复转写——F4）；
                # 空串零键值语义=G3 无图历史轮逐字节
                "vision_note": ctx.vision_note,
                # ref_no 账本重建（[n]↔sources 映射稳定，§2.12 v1.28）；
                # outline/subagent_reports 缺省空——state-only 不落库结构性不可重建
                "collected_sources": list(ctx.collected_sources),
            }
            final_state: dict[str, Any] = {"collected_sources": ctx.collected_sources}
            graph = (
                self._deep_regenerate_graph
                if self._deep_regenerate_graph is not None
                else deep_regenerate_graph
            )
        else:
            initial_state = {
                "turn_id": turn_id,
                "thread_id": thread_id,
                "user_id": str(turn.user_id),
                "mode": "fast",
                "query": ctx.query,
                "chat_model_key": chat_model_key,
                # P2-5（批次 2b §11 清偿）：死键删除（同上注——键已随 ADR-M3 下线；
                # synthesis 不消费历史的语义由微图拓扑承载——不重检索、不改写）
                "query_lang": ctx.query_lang,
                "spec": dict(ctx.spec_payload),
                "images": [],  # images 不重发（§2.12）
                # M4 批次 3（REQ-025）：附图转写成品块读回（零重复转写——F4）
                "vision_note": ctx.vision_note,
                "fused": ctx.fused,
                "search_strategy": ctx.search_strategy,
                "answerable_from_knowledge": False,  # 保守缺省（决策 10）
            }
            # M5 记忆注入（首轮/resume 同款钩子——v1.13 起 regenerate 也载齐
            # memory_block/memory_inventory_block/memory_inventory_hits；Synthesis
            # 入口 resolve_memory_block 同一判据）；首写 memory_hits 仅当旧行缺投影
            regen_pack = await self._apply_memory_injection(ctx, turn, initial_state)
            await self._maybe_persist_regenerate_memory_hits(ctx, turn, regen_pack)
            final_state = {
                "search_strategy": ctx.search_strategy,
                "fused": ctx.fused,
            }
            graph = (
                self._regenerate_graph
                if self._regenerate_graph is not None
                else regenerate_graph
            )
        async with asyncio.timeout(timeout_s):
            graph_stream = graph.astream(
                initial_state,
                config={
                    "configurable": {
                        "thread_id": thread_id,
                        "turn_id": turn_id,
                        "cancel_flags": self._cancel_flags,  # 同一进程级标志引用
                        "model_mapping": dict(ctx.mapping_payload),
                    },
                    # 观测面与常规轮同构（ARCH §6.6：trace root=turn、session=thread）；
                    # usage collector 并列注入（M2 批次 1 方案 A——regenerate 成功收束
                    # 亦走 _finish_completed 填值）
                    "callbacks": [
                        *build_turn_callbacks(
                            thread_id=thread_id,
                            turn_id=turn_id,
                            user_id=str(turn.user_id),
                            mode=mode,
                        ),
                        ctx.usage_collector,
                    ],
                    "metadata": {
                        "langfuse_session_id": thread_id,
                        "langfuse_user_id": str(turn.user_id),
                        "langfuse_tags": [f"mode:{mode}", "regenerate"],
                        "turn_id": turn_id,
                        "mode": mode,
                    },
                },
                stream_mode=["messages", "updates", "custom"],
                subgraphs=True,
            )
            async for namespace, stream_mode, chunk in graph_stream:
                cancel_reason = self._cancel_flags.pop(turn_id, None)
                if cancel_reason is not None:
                    try:  # 显式收口（同 VR-2 口径：取消即停，不等 GC）
                        await graph_stream.aclose()
                    except Exception as close_exc:  # noqa: BLE001 —— 仅告警不吞取消语义
                        AgentLog(
                            message=f"regenerate 取消收口 aclose 异常（忽略）：{close_exc!r}",
                            graph="turn_runner",
                        ).warning()
                    break
                if stream_mode == "custom":
                    await self._translate_custom(ctx, chunk)
                elif stream_mode == "messages" and _messages_gate(
                    ctx.mode, namespace, chunk, regenerate=True
                ):
                    # regenerate 微图直跑（无子图嵌套）：fast 门控=synthesis 节点帧
                    # （口径不变零回退）；deep 门控=writer 节点帧（零段 namespace——
                    # _is_regenerate_writer_messages 专用判据）
                    await self._translate_message_chunk(ctx, chunk)
                elif stream_mode == "updates" and not namespace:
                    for update in chunk.values():
                        if isinstance(update, Mapping):
                            _merge_graph_update(final_state, update)
        self._cancel_flags.pop(turn_id, None)  # 防御：清理残留标志
        if cancel_reason is not None:
            await self._finish_canceled(
                turn_id, thread_id, reason=cancel_reason,
                source_count=ctx.sources_count, stages=ctx.stages, merge_stages=True,
                thinking_segments=ctx.thinking_segments,
            )
            self._nudge_thread(thread_id)
            return
        # deep 再失败分流（§2.12 v1.28：兜底产出收束对 deep 同构适用——deep_writer
        # 失败语义兜底不终止、不置 degraded，errors 标记为判据；零 error 事件，
        # done(finish=degraded, degraded_reason=None)，regenerate 轮恒有 sources →
        # 500101 不可达口径通用）。fast 分支该形态经 SynthesisFallback 异常收口，
        # final_state 无标记——分支不可达，零回退。
        if ctx.mode == "deep" and has_writer_fallback(final_state.get("errors")):
            answer_md = final_state.get("answer_md")
            await self._finish_synthesis_fallback(
                ctx,
                SynthesisFallback(
                    answer_md=str(answer_md) if isinstance(answer_md, str) else "",
                    kind=(
                        "synthesis_digest"
                        if is_writer_fallback_digest(answer_md)
                        else "synthesis_partial"
                    ),
                    # failure 取值来源：deep writer 兜底轮的失败类别来自图内 errors[] 标记
                    # （非流内异常，无 classify_failure_kind 可分类）→ 固定标注
                    # llm_call_failed（枚举文档见 SynthesisFallback docstring）。
                    # 不传 fused：deep 轮无 parent_sources 消费面（register 零补行）。
                    failure="llm_call_failed",
                    attempts=1,
                    source_count=ctx.sources_count,
                ),
            )
            return
        await self._finish_completed(ctx, final_state)

    async def _reload_turn_for_failure(self, turn_id: str, turn: Any | None) -> Any | None:
        """失败收束的行获取：已加载即用；加载段失败（DB 瞬断）时重载一次。

        重载仍失败属不可恢复（收束本身也要写库）——记 ERROR 后交由进程重启的
        孤儿清理兜底，不在此处再抛（避免 BackgroundTask 未处理异常）。
        """
        if turn is not None:
            return turn
        try:
            return await self._load_turn(turn_id)
        except Exception as reload_exc:  # noqa: BLE001
            AgentLog(
                message=(
                    "regenerate 失败收束重载轮行异常（放弃收束，孤儿清理兜底）："
                    f"{type(reload_exc).__name__}: {str(reload_exc)[:200]}"
                ),
                graph="turn_runner",
            ).error(reload_exc)
            return None

    async def _finish_regenerate_failure(
        self,
        turn_id: str,
        turn: Any | None,
        ctx: _RunContext | None,
        *,
        code: str,
        message: str,
        exc: Exception | None = None,
        degraded_reason: str | None = None,
    ) -> None:
        """regenerate 失败收束（sources 必有 → 恒降级形态；零内容分支不可达）。

        组装/加载段异常（ctx 未建成，turn 可能为 None）回落最小 ctx：turn 缺失时
        先重载一次（DB 瞬断恢复路径），仍不可得则记 ERROR 放弃（孤儿清理兜底）；
        sources_count 现场补查（done.source_count 沿该轮累计不变，§7.2 regenerate 注），
        stages 空表（无新增时间线段）。
        """
        if turn is None:
            turn = await self._reload_turn_for_failure(turn_id, turn)
        if turn is None:
            return
        if ctx is None:
            ctx = _RunContext(
                turn_id=str(turn.id),
                thread_id=str(turn.thread_id),
                user_id=turn.user_id,
                mode=str(turn.mode),
                query=str(turn.query),
                query_lang=str(turn.query_lang or "en"),
                regenerate=True,
            )
            ctx.sources_count = await self._count_sources(str(turn.id))
        await self._finish_degraded_with_error(
            ctx, code=code, message=message, exc=exc, degraded_reason=degraded_reason
        )

    async def _build_regenerate_context(self, turn: Any) -> _RunContext:
        """regenerate 输入重建（§2.12 决策 10）：sources 行 → fused；spec/mapping 新快照。

        **regenerate 复净**（B13 sanitize 通道）：常规轮的 query 脱敏发生在图内
        （sanitize 改写 state.query，落库 turns.query 恒原文）；微图跳过 pre_route
        直达 synthesis——此处对落库原文复跑同款 sanitize。safety 配置经本路径捕获的
        spec 快照读取（与主路径同源，OQ-11）；不可用/enabled=false →
        load_safety_config 返回 None，按契约 fail-open 不脱敏。

        **取舍钉注**：regenerate 仅复跑 sanitize（PII 复净），不复跑 danger/profanity
        拒绝通道（Layer 1/2 均不经微图）——safety 关闭期完成的轮在其后热更开启后
        regenerate 会直送 synthesis，该灰度窗口取舍随 M4 R19 裁决（复跑 scan_lexicon
        或维持现状）。
        """
        turn_uuid = uuid.UUID(str(turn.id))
        async with self._session_factory() as session:
            source_rows = (
                await session.scalars(
                    select(Source)
                    .where(Source.turn_id == turn_uuid)
                    .order_by(Source.ref_no.asc())
                )
            ).all()
            strategy = await self._load_search_strategy(session, turn_uuid)
        spec_payload = self._capture_spec_payload()  # 当次新快照（热更后的提示词/映射）
        query = str(turn.query)
        if load_safety_config(spec_payload) is not None:
            query = sanitize(query, detect_pii(query))
        ctx = _RunContext(
            turn_id=str(turn.id),
            thread_id=str(turn.thread_id),
            user_id=turn.user_id,
            mode=str(turn.mode),
            query=query,
            query_lang=str(turn.query_lang or "en"),
            spec_payload=spec_payload,
            mapping_payload=self._capture_mapping_payload(),
            regenerate=True,
        )
        ctx.usage_collector = UsageCollector()  # 轮级 usage 累计（M2 批次 1 方案 A）
        ctx.sources_count = len(source_rows)
        ctx.fused = [
            {
                "url": row.url,
                "title": row.title,
                "snippet": row.snippet or "",
                "score": float(row.score) if row.score is not None else 0.0,
            }
            for row in source_rows
        ]
        # deep 分支输入（§2.12 v1.28）：collected_sources=ref_no 账本重建（writer
        # 来源块 [n]=ref_no、finalize 引用核对账本——行 ref_no 原值直取不重编号）；
        # fast 分支零消费（fused 即综合上下文，零回退）
        ctx.collected_sources = [
            _rebuild_collected_source(index, row)
            for index, row in enumerate(source_rows, start=1)
        ]
        ctx.search_strategy = strategy
        # M4 批次 3（F4 读回通道——regenerate 轮零重复转写）：turn 行 vision_note
        # （成品块）读入 ctx → 微图 state 注入（synthesis/_user_content 与 deep
        # writer/_user_section 消费面不变；无附图历史轮恒空串=零注入零波及）
        ctx.vision_note = str(getattr(turn, "vision_note", None) or "")
        return ctx

    @staticmethod
    async def _load_search_strategy(
        session: AsyncSession, turn_uuid: uuid.UUID
    ) -> str:
        """自 turn_events 的 `stage(rewrite,done).extra.strategy` 重建检索策略（缺省 web）。

        §2.12 决策 10：direct 轮零来源天然不可 regenerate；verify/web 轮按原值切
        synthesis 变体；事件缺行/畸形一律回落 web（灰度安全，同 state 侧归一）。
        """
        rows = (
            await session.scalars(
                select(TurnEvent)
                .where(
                    TurnEvent.turn_id == turn_uuid,
                    TurnEvent.event_type == "stage",
                )
                .order_by(TurnEvent.seq.asc())
            )
        ).all()
        for row in rows:
            payload = row.payload if isinstance(row.payload, dict) else {}
            if payload.get("stage_key") != "rewrite" or payload.get("status") != "done":
                continue
            extra = payload.get("extra")
            if isinstance(extra, Mapping):
                strategy = extra.get("strategy")
                if strategy in ("direct", "verify", "web"):
                    return str(strategy)
        return "web"

    async def _count_sources(self, turn_id: str) -> int:
        """该轮 sources 行数（regenerate 失败兜底路径的 done.source_count 来源）。"""
        async with self._session_factory() as session:
            rows = (
                await session.scalars(
                    select(Source.id).where(Source.turn_id == uuid.UUID(turn_id))
                )
            ).all()
        return len(rows)

    # ---- 短事务持久化（TurnRunner 例外：写入即 commit 即归还连接）----

    async def _persist_terminal(
        self,
        turn_id: str,
        *,
        status: str,
        answer_md: str | None = None,
        error: dict[str, Any] | None = None,
        cancel_reason: str | None = None,
        stages: list[dict[str, Any]] | None = None,
        degraded_reason: str | None = None,
        rewritten_queries: list[str] | None = None,
        query_type: str | None = None,
        merge_stages: bool = False,
        preserve_duration: bool = False,
        clear_error: bool = False,
        duration_offset_ms: int = 0,
        usage: dict[str, Any] | None = None,
        vision: dict[str, Any] | None = None,
    ) -> tuple[datetime, int] | None:
        """终态落 turns（条件收口：行锁 + 终态重查，终态绝不被覆写）。

        duration 口径=「提交→done」：finished_at − created_at（data-model.md §1.3）。
        返回 (finished_at, duration_ms) 供 done payload 复用（先落库后发事件）；
        返回 None = 行已终态（cancel 与图收尾的交错竞态本方落败，评审 P1）——
        调用方必须跳过 done/error 发布，杜绝双终态事件（winner 已发布其一）。
        行锁（FOR UPDATE）+ 锁内终态重查与「UPDATE ... WHERE status NOT IN final
        0 行命中跳过」语义等价：锁持有期内无并发写者，重查即裁决。

        regenerate 口径（api.md §2.5/§2.12 v1.19，决策 14）：
        - `merge_stages=True`：保留原 `timing.stages` 并**追加**新 write 段（不覆写——
          回看时间线呈现两段 write 即完整轨迹）；
        - `preserve_duration=True`：`duration_ms` 不覆写（保持「提交→首次 done」口径，
          P50 采样排除 regenerate 轮）；`finished_at` 仍刷到本次终态时刻（最新 done
          语义，§7.1 通道重开注）；
        - `clear_error=True`：成功路径清旧 `error`/`degraded_reason`（旧值属上一轮
          失败留痕，成功后 §2.5 不应再呈现 degraded/error）。
        """
        async with self._session_factory() as session:
            row = await session.get(Turn, uuid.UUID(turn_id), with_for_update=True)
            if row is None:
                # 编程错误兜底（轮被并发删除）；不阻塞事件面收尾
                now = datetime.now(UTC)
                return now, 0
            # 抢占轮到达终态（胜/败两分支都算终态可见）：清线程级抢占标记，
            # 既有 queued 轮恢复常规 FIFO 启动（裁决 A）
            self._forget_preempt(str(row.thread_id), turn_id)
            if row.status in FINAL_STATUSES:
                return None  # 终态竞态落败：winner 已发布终态事件，本方零事件退出
            now = datetime.now(UTC)
            row.status = status
            if answer_md is not None:
                row.answer_md = answer_md
            # M4 批次 3 vision 载体（api.md §2.5 v1.49 timing.vision 三键）：
            # - 显式传 vision（附图且转写成功非空轮）→ 写入；
            # - 未传且 merge/preserve（regenerate/resumed）→ 沿既有 timing.vision
            #   保留（regenerate 不覆写沿 duration_ms 不覆写同口径；恢复轮保留阶段 1
            #   awaiting 快照已落的 vision 键——F3）；
            # - 其余（无图轮/失败/disabled/过滤命中）→ 零键（timing 形状与现状逐字节）。
            prior_timing = row.timing if isinstance(row.timing, dict) else {}
            if merge_stages:
                existing = prior_timing.get("stages") if isinstance(prior_timing, dict) else []
                new_timing: dict[str, Any] = {"stages": [*(existing or []), *(stages or [])]}
            else:
                new_timing = {"stages": stages or []}
            if isinstance(vision, dict):
                new_timing["vision"] = vision
            elif (merge_stages or preserve_duration) and isinstance(
                prior_timing.get("vision"), dict
            ):
                new_timing["vision"] = prior_timing["vision"]
            row.timing = new_timing
            # usage（M2 批次 1 方案 A）：_finish_completed 与 _finish_synthesis_fallback
            # 传轮级 collector 累计值（兜底轮语义=仅计已消耗的失败尝试 token，成功侧零
            # ——digest 零 LLM）；未传（失败/取消路径）保持 {} 旧形态（UsageBrief 全可空）
            row.usage = usage if usage is not None else {}
            row.finished_at = now
            if row.started_at is None:  # 失败/取消路径可能未经 promote（防御）
                row.started_at = now
            if not preserve_duration or row.duration_ms is None:
                # duration 口径=「提交→done 减 awaiting」（api.md §2.5 v1.37
                # hitl-OQ-03：带审批轮 duration_ms 扣除 awaiting 时长，
                # duration_offset_ms=阶段 2 恢复注入的 awaiting_ms）
                row.duration_ms = max(
                    0,
                    int((now - row.created_at).total_seconds() * 1000)
                    - duration_offset_ms,
                )
            if error is not None:
                row.error = error
            elif clear_error:
                row.error = None
            if cancel_reason is not None:
                row.cancel_reason = cancel_reason
            if degraded_reason is not None:
                row.degraded_reason = degraded_reason
            elif clear_error:
                row.degraded_reason = None
            if rewritten_queries is not None:
                row.rewritten_queries = rewritten_queries
            # 0015（v1.24 落痕）：题型随终态写入；None=不写（无 final_state 的收尾面
            # ——直接落库的取消/R30 收口/regenerate 失败等——保持列现值：首跑取消轮
            # 列值从未写过恒 null，regenerate 二次终态不得把首跑题型覆写为 NULL；
            # 有 final_state 的收尾面（completed/degraded/failed/兜底）显式传值）
            if query_type is not None:
                row.query_type = query_type
            await session.commit()
            return now, int(row.duration_ms or 0)

    async def _persist_parent_source_appends(
        self, ctx: _RunContext, final_state: dict[str, Any]
    ) -> None:
        """成功收束侧的引用映射持久化面（REQ-017，api.md §2.4 v1.28）——取
        final_state["fused"] 交给 `_persist_supply_appends`（判据/语义见该函数）。"""
        await self._persist_supply_appends(ctx, final_state.get("fused"))

    async def _persist_supply_appends(self, ctx: _RunContext, fused: Any) -> None:
        """供给面超出事件累计数的条目补建 sources 行（success 与兜底收束共用入口）。

        synthesis 把**供给面**父轮来源卡并入 fused 返回（v1.70：全部扩展卡，不按引用
        紧缩）后，fused 超出 sources 事件累计数（ctx.sources_count）的尾部条目=父轮
        扩展卡——补建 sources 行（ref_no=fused 轮内位置）并同步 ctx.sources_count，
        done.source_count ↔ §2.5 sources[] 双向一致。

        - **零 SSE 事件面变更**：不补发 sources 事件（§7.4 快速序列 sources→images→
          write 的钉序不破、无第二批次），前端零新增消费面——补行行仅在终态 REST 面
          （§2.5 sources[] 自表重建）可见；流式期 [n] 落在父轮卡段时卡片待终态补齐
          （AnswerRenderer 既有 [n]↔sources 联动按 ref_no 匹配，缺卡不炸）；
        - generic 判据=「fused > 事件累计数」：常规轮事件批=fused 全量
          （fuse_rerank `enumerate(fused, start=1)`）结构性不触发；regenerate 轮门禁
          （`ctx.regenerate`——微图 fused 自 sources 行重建，补行会撞
          uq_sources_turn_ref 唯一约束；done.source_count 沿轮累计口径由
          _build_regenerate_context 现场补查承担）；
        - **兜底收束同口径**（2026-11-21 终审 P3 兑现）：parented 轮走
          `_finish_synthesis_fallback` 时传 `fallback.fused`（供给面，含父轮扩展卡）
          ——partial 正文合法保留的 [N+1..] 与补行 ref_no 恒等，悬空差集为空；
          非父轮/deep/regenerate 兜底该值为 None → 零补行面；
        - 短事务例外（铁律 10 同 TurnRunner 口径）：图终态后的图外段自管 commit；
          列语义与 _publish_and_persist 的 Source 构造同源（score Decimal 化）。
        """
        if ctx.regenerate:
            return
        if not isinstance(fused, list) or len(fused) <= ctx.sources_count:
            return
        pending = fused[ctx.sources_count:]
        async with self._session_factory() as session:
            for offset, item in enumerate(pending, start=ctx.sources_count + 1):
                card = item if isinstance(item, Mapping) else {}
                card = _clamp_source_item(card, face="supply_append")
                score = card.get("score")
                session.add(
                    Source(
                        id=uuid.uuid4(),
                        turn_id=uuid.UUID(ctx.turn_id),
                        user_id=uuid.UUID(str(ctx.user_id)),
                        ref_no=int(offset),
                        source_type=str(card.get("source_type") or "web"),
                        title=str(card.get("title") or ""),
                        url=card.get("url"),
                        snippet=card.get("snippet"),
                        score=Decimal(str(score)) if score is not None else None,
                        # REQ-071：rerank 分无条件写（PRD A57 GWT#6——不受
                        # supply_floor.enabled 门控；无分/未跑=null）
                        rerank_score=_decimal_or_none(card.get("rerank_score")),
                        # B19 KB 来源回链（供给面补行同口径——引用供给编号恒等）
                        kb_doc_id=card.get("kb_doc_id"),
                        kb_chunk_ids=(
                            [str(card["kb_chunk_id"])] if card.get("kb_chunk_id") else None
                        ),
                    )
                )
            await session.commit()
        ctx.sources_count = len(fused)

    def _kb_retriever(self) -> Any:
        """KB 检索通道生产装配（B19——惰性单例 get_kb_retriever；与 get_kb_pipeline
        的 es_indexer 惰性 import 同款：装配缺失/依赖未装不阻断服务启动）。"""
        from app.rag.retrieval import get_kb_retriever

        return get_kb_retriever()

    async def _publish_and_persist(
        self,
        ctx: _RunContext,
        event_type: str,
        business: dict[str, Any],
        *,
        sources_batch: list[dict[str, Any]] | None = None,
        rerank_scores: list[Any] | None = None,
    ) -> SseEvent:
        """发布（EventBus 盖章线程级 seq）→ 同 seq 落 turn_events（同一短事务）。

        sources 事件在**同一短事务**内写 sources 表（ref_no 唯一约束语义；
        score/Decimal 化——jsonb 里的 float 经 str() 精确转换）。
        source_id 单一事实源（data-model.md §1.5「id 即 api.md 的 source_id」）：
        先建行定 id、以行 id 回写事件 batch 后再发布——§7.2 sources 事件 /
        turn_events payload / §2.5 sources[] 三面同 id 可对账（评审 P2）；
        回写为拷贝重写，不改图侧入参 dict。

        `rerank_scores`（REQ-071）：fuse_rerank 内部信号分值与 batch 条目 index 对位
        ——仅写 sources.rerank_score 列，**不进事件 payload**（api.md v1.53 零字段变更）；
        无分/未跑/对位缺失=None。**长度不齐=对位失配证据 → 整批全 null**（错位分值
        比无分更危险——不猜测对位，P1-2 修复轮）。
        """
        source_rows: list[Source] = []
        if sources_batch:
            # D2-01 截断护栏（限长 varchar 列）先行于行构造——SSE batch 重写与
            # 落库行共用同一批截断拷贝（三面同源可对账）。
            clamped_batch = [
                _clamp_source_item(item, face="sources_event") for item in sources_batch
            ]
            aligned_scores = (
                rerank_scores
                if isinstance(rerank_scores, list) and len(rerank_scores) == len(clamped_batch)
                else None
            )
            for index, item in enumerate(clamped_batch):
                score = item.get("score")
                # REQ-071：rerank 分无条件写（PRD A57 GWT#6——不受 supply_floor.enabled
                # 门控；无分/未跑=null）——分值来自内部信号（按 index 对位）
                rerank_score = aligned_scores[index] if aligned_scores is not None else None
                source_rows.append(
                    Source(
                        id=uuid.uuid4(),
                        turn_id=uuid.UUID(ctx.turn_id),
                        user_id=uuid.UUID(str(ctx.user_id)),
                        ref_no=int(item["ref_no"]),
                        source_type=str(item["source_type"]),
                        title=str(item.get("title", "")),
                        url=item.get("url"),
                        snippet=item.get("snippet"),
                        score=Decimal(str(score)) if score is not None else None,
                        rerank_score=_decimal_or_none(rerank_score),
                        # B19 KB 来源回链（0013 列接线——plan B5）：web 卡两列 None
                        kb_doc_id=item.get("kb_doc_id"),
                        kb_chunk_ids=(
                            [str(item["kb_chunk_id"])] if item.get("kb_chunk_id") else None
                        ),
                    )
                )
            business["batch"] = [
                {**item, "source_id": str(row.id)}
                for item, row in zip(clamped_batch, source_rows)
            ]
        stamped = await self._bus.publish(
            ctx.turn_id,
            SseEvent(thread_id=ctx.thread_id, event_type=event_type, data=business),
        )
        async with self._session_factory() as session:
            session.add(
                TurnEvent(
                    thread_id=uuid.UUID(ctx.thread_id),
                    turn_id=uuid.UUID(ctx.turn_id),
                    seq=stamped.seq if stamped.seq is not None else 0,
                    event_type=event_type,
                    payload=business,
                )
            )
            for row in source_rows:
                session.add(row)
            await session.commit()
        return stamped

    async def _publish_only(self, ctx: _RunContext, event_type: str, data: dict[str, Any]) -> None:
        """只发布不落库（token/thinking——ADR-003 第 4 条不入 turn_events）。"""
        await self._bus.publish(
            ctx.turn_id,
            SseEvent(thread_id=ctx.thread_id, event_type=event_type, data=data),
        )

    # ---- 终态收尾（不变式：先落 turns 再 publish done）----

    async def _flush_thinking_segments(
        self, ctx: _RunContext, segments: list[dict[str, Any]]
    ) -> None:
        """阶段段思考链聚合帧 flush（B23/REQ-070，api.md §7.1 v1.52）。

        每段一条 `{stage_key, content[, truncated]}`——`_publish_and_persist` 占线程级
        seq、入 EventBus 内存重放缓冲、落 turn_events（ADR-003 第 4 条随 v1.52 修订的
        落库子集扩员，沿 memory/approval_* 先例）。调用点全部在 done/error 发布**之前**
        （序列不变量：聚合帧晚于同段全部 delta、早于轮终态 done）。

        **逐段降级（B23 修复轮 F2）**：单段发布/落库失败属增强层降级——WARN 留痕
        （stage_key + 异常类名，零内容回显）后继续其余段，绝不阻断终态收尾（对齐
        M5 增强层「任何失败都不外泄、不打断主链路」先例）。
        """
        for segment in segments:
            try:
                payload: dict[str, Any] = {
                    "stage_key": str(segment["stage_key"]),
                    "content": str(segment["content"]),
                }
                if segment.get("truncated"):
                    payload["truncated"] = True  # 可选键：仅截断时出现（不走 null/false）
                await self._publish_and_persist(ctx, "thinking", payload)
            except Exception as exc:  # noqa: BLE001 —— 增强层降级（WARN 不阻塞终态）
                key = segment.get("stage_key") if isinstance(segment, Mapping) else None
                AgentLog(
                    message=(
                        "思考链聚合帧发布失败（跳过继续收尾）："
                        f"stage_key={key!r} {type(exc).__name__}"
                    ),
                    graph="turn_runner",
                ).warning()

    async def _flush_thinking_aggregates(self, ctx: _RunContext) -> None:
        """轮终态单点 flush：flush 全部已收口阶段段并清空（防御重复调用双发）。

        整体兜底（B23 修复轮 F2）：聚合帧属增强层——任何未预期异常 WARN 后吞掉并
        继续发终态（`_flush_thinking_segments` 已逐段降级，此处兜残余形态）；清空
        放 finally，防重复 flush 双发。
        """
        if not ctx.thinking_segments:
            return
        try:
            await self._flush_thinking_segments(ctx, ctx.thinking_segments)
        except Exception as exc:  # noqa: BLE001 —— 增强层降级（WARN 不阻塞终态）
            AgentLog(
                message=(
                    "思考链聚合 flush 异常（已降级继续收尾）："
                    f"{type(exc).__name__}"
                ),
                graph="turn_runner",
            ).warning()
        finally:
            ctx.thinking_segments.clear()

    async def _persist_query_type(self, turn_id: str, query_type: str) -> None:
        """轮次题型单列落库（0015/§1.3 v1.24 B22 落痕写侧——审计行 query_type
        标定分组面）。短事务（TurnRunner 例外先例）：终态行仅补可空列，行缺失
        （并发删除）静默跳过——零事件面零回滚语义。"""
        async with self._session_factory() as session:
            row = await session.get(Turn, uuid.UUID(turn_id))
            if row is None:
                return
            row.query_type = query_type
            await session.commit()

    async def _collect_decision_divergence(
        self,
        ctx: _RunContext,
        final_state: dict[str, Any],
        *,
        turn_status: str,
    ) -> None:
        """decision 分歧样本旁路落库（data-model §1.21 v1.26 / 方案 §3.2）。

        门（顺序即语义，短路即零成本）：
        1. `ctx.mode == "fast"`（deep 轮无 rewrite/decision）；
        2. `ctx.rewrite_shadow_extra` 非空（轮内确有 shadow 双跑 done 帧）；
        3. `fast.decision.shadow_collect == true`（终态读 prompts 快照——采集面独立
           kill switch，缺省 false G3；与 shadow 解耦）；
        4. **枚举列非法**（已给字符串但越出 QueryType/SearchStrategy 枚举——非法 LLM
           输出导致该轮样本跳过，带 turn_id 告警留痕，不落脏行）；
        5. `build_sample` 内部其余跳过规则（light 兜底帧 / mask=0 / light 字段缺失）。

        `INSERT ... ON CONFLICT DO NOTHING`（UNIQUE(turn_id) / UNIQUE(query_hash) 任一
        冲突静默跳过——同 hash 二次落行=零）。**任何写入异常只告警吞掉**（旁路面，
        不影响轮终态与事件面）；告警只记 mask / 计数 / 列名，**零 query 内容**（§5 纪律）。
        落库前 `session.get(Turn)` 判行在（防并发删除时 FK warning——行缺失静默跳过先例）。
        """
        if ctx.mode != "fast" or not ctx.rewrite_shadow_extra:
            return
        collect = resolve_shadow_collect()
        if not collect:
            return
        # 枚举列非法（已给但越界）→ 跳过 + turn_id 告警留痕（Fix 4）
        observation = ctx.rewrite_shadow_extra.get("decision_shadow")
        if isinstance(observation, Mapping):
            violations = enum_violations(
                observation.get("query_type"),
                observation.get("search_strategy"),
                final_state.get("query_type"),
                final_state.get("search_strategy"),
            )
            if violations:
                AgentLog(
                    message=(
                        "decision 分歧样本跳过：枚举列非法 "
                        f"{violations}（turn_id={ctx.turn_id}）"
                    ),
                    graph="turn_runner",
                ).warning()
                return
        sample = build_sample(
            mode=ctx.mode,
            turn_status=turn_status,
            query=ctx.query,
            query_lang=ctx.query_lang,
            history=ctx.history,
            final_state=final_state,
            shadow_extra=ctx.rewrite_shadow_extra,
            shadow_collect=collect,
            rewrite_pass_count=ctx.rewrite_shadow_done_count or 1,
        )
        if sample is None:
            return
        try:
            async with self._session_factory() as session:
                # 行缺失静默跳过（并发删除先例——_persist_query_type 同款；防 FK warning，Fix 9）
                if await session.get(Turn, uuid.UUID(ctx.turn_id)) is None:
                    return
                statement = (
                    pg_insert(DecisionDivergenceSample)
                    .values(id=uuid.uuid4(), turn_id=uuid.UUID(ctx.turn_id), **sample)
                    .on_conflict_do_nothing()
                )
                await session.execute(statement)
                await session.commit()
        except Exception as exc:  # noqa: BLE001 —— 旁路采集失败不拖垮主流程（只告警）
            AgentLog(
                message=(
                    "decision 分歧样本落库失败（旁路，不影响轮终态）："
                    f"{type(exc).__name__}（mask={sample.get('divergence_mask')}）"
                ),
                graph="turn_runner",
            ).warning()

    async def _finish_completed(
        self, ctx: _RunContext, final_state: dict[str, Any], query_type: str | None = None
    ) -> None:
        answer_md = final_state.get("answer_md")
        # deep 熔断降级分流（M2 批次 1，api.md §7.2 degraded_reason 枚举）：deep 成功
        # 收束读 DeepState.degraded_reason——guards 触发（timeout|budget）→
        # turns.status=degraded + done(finish=degraded, degraded=True, 同值)；
        # 成功收束面零 error 事件（降级报告已由图内 degraded_writer 产出，非故障中途
        # 降级；500301 现行 timeout 映射=TurnRunner 硬超时失败路径，不受影响）。
        # fast 不读该键（零回退——FastState 无该键且 mode 门控显式排除）；既有
        # degraded=True→source_failure 派生口径不变（ARCH §6.2 二分）。
        deep_reason = (
            final_state.get("degraded_reason") if ctx.mode == "deep" else None
        )
        guard_degraded = deep_reason in ("timeout", "budget")
        # 图内降级留痕接线（§6.2）：search 单源失败/备位装载 → FastState.degraded=True
        # → done.degraded=True + degraded_reason=source_failure（turns.degraded_reason 列同步）
        degraded = bool(final_state.get("degraded")) or guard_degraded
        if guard_degraded:
            degraded_reason: str | None = str(deep_reason)
        elif degraded:
            degraded_reason = "source_failure"
        else:
            degraded_reason = None
        finish = "degraded" if guard_degraded else "completed"
        # deep 快照回填（M2 批次 4——批次 2 注⑦闭合）：state.snapshots（url→
        # snapshot_id，research 读后回写经 record_snapshot 落 state）→ sources
        # .snapshot_id（只补空——ref_no 账本/其余列零触碰；§2.5 snapshot_available
        # 推导翻真、§5.1 快照查看可达）。短事务（TurnRunner 例外先例同款）。
        if is_deep_mode(ctx.mode):
            snapshots = final_state.get("snapshots")
            if isinstance(snapshots, list) and snapshots:
                await backfill_source_snapshot_ids(
                    self._session_factory, ctx.turn_id, snapshots
                )
        # REQ-017 引用映射持久化面：synthesis 命中父轮来源卡并入 fused 返回 →
        # 超出事件累计数的条目补建 sources 行 + ctx.sources_count 对齐
        # （done.source_count ↔ §2.5 sources[] 双向一致；零 SSE 事件面变更）。
        await self._persist_parent_source_appends(ctx, final_state)
        self._log_search_strategy(ctx, final_state, degraded=degraded)
        self._log_safety(final_state)
        raw_queries = final_state.get("rewritten_queries")
        rewritten = (
            [str(q) for q in raw_queries]
            if isinstance(raw_queries, list)
            else None
        )
        persisted_answer = answer_md if isinstance(answer_md, str) else None
        # 0015（v1.24 落痕）：题型落库值——state 八值枚举内原样，其余/非 str 落
        # null（不写 "other" 兜底）；rewrite 前失败轮无该键自然 None。恢复轮
        # （阶段 2 跳过 rewrite）调用方经 query_type 参数注入载荷值（终验 P1）
        persisted_query_type = (
            query_type
            if query_type is not None
            else _query_type_or_none(final_state.get("query_type"))
        )
        # 轮级 usage 累计（M2 批次 1 方案 A，fast/deep 通用）：collector 在 astream
        # 运行期随 callbacks 累计（on_llm_end），done 时刻原子可得（探针 §3 方案 A
        # 「done.usage 同轮同事务原子携带」）；零用量轮（桩流）→ {} 旧形态。
        usage = ctx.usage_collector.total() if ctx.usage_collector is not None else {}
        # 图外钩子判定（api.md §7.1/§7.2 四条件，全部读轮发起时的 spec 快照——OQ-11）：
        # 达标才在 done 发布**之前**向 EventBus 登记保活窗口（登记晚于 done 会让
        # 晚订阅/重放路径判定不到「应等待」，形成窗口悬挂）
        followups_settings = resolve_followups_settings(ctx.spec_payload)
        followups_expected = should_generate_followups(
            settings=followups_settings,
            mode=ctx.mode,
            status=finish,
            answer_md=persisted_answer,
            # M7/REQ-076：文件生成意图轮抑制（判定基于意图而非结果——失败轮同样
            # 抑制；缺省 False=既有矩阵逐字节，ctx.file_gen_intent 缺席零行为）
            file_gen_intent=ctx.file_gen_intent,
        )
        # 保活窗口 = Nacos 键值 + 代码侧排队延迟（2026-12-06 用户裁决）：followups
        # 生成推迟 _FOLLOWUPS_DEFER_SECONDS 再起跑，窗口不同步加长会把「生成不晚于
        # 窗口完成」不变量打破（§7.1 无悬挂态）；延迟为代码常量，Nacos 键语义不变。
        if followups_expected:
            self._bus.expect_followups(
                ctx.turn_id,
                window_ms=followups_settings.sse_hold_window_ms
                + int(_FOLLOWUPS_DEFER_SECONDS * 1000),
            )
        outcome = await self._persist_terminal(
            ctx.turn_id,
            status=finish,
            answer_md=persisted_answer,
            stages=ctx.stages,
            degraded_reason=degraded_reason,
            rewritten_queries=rewritten,
            query_type=persisted_query_type,
            # regenerate 口径（§2.12 v1.19）：stages 追加、duration_ms 不覆写、
            # 成功后清旧 error/degraded_reason（旧值属上一轮失败留痕）
            merge_stages=ctx.regenerate or ctx.resumed,
            preserve_duration=ctx.regenerate,
            clear_error=ctx.regenerate,
            # B22 两阶段（api.md §2.5 v1.37）：duration 扣除 awaiting 时长
            # （阶段 2 恢复注入；阶段 1 轮恒 0=口径不变）
            duration_offset_ms=ctx.awaiting_ms,
            usage=usage,
            # M4 批次 3：timing.vision 三键（附图且转写成功非空轮非 None；
            # 恢复/regenerate 轮经 merge/preserve 分支沿既有 timing.vision 保留——F3）
            vision=ctx.vision_timing,
        )
        if outcome is not None:
            # B22 落痕写侧（0015/§1.3 v1.24，评审修复轮 F1）：轮次题型终态落库——
            # final_state.query_type（fast=rewrite / deep=planner 结构化产出经 state
            # 回填）；值缺省/非法不写保持 null（列 nullable——M2 桩期存量轮形态）；
            # 短事务单列写（backfill_source_snapshot_ids 同款 TurnRunner 例外先例，
            # 终态行仅补可空列、零事件面）
            _query_type = final_state.get("query_type")
            if isinstance(_query_type, str) and _query_type.strip():
                await self._persist_query_type(ctx.turn_id, _query_type.strip()[:16])
            # decision 分歧样本采集（§1.21 v1.26 / 方案 §3.2）：与 _persist_query_type
            # 同位置的独立短事务旁路（门判读在采集器内；任何异常只告警吞掉，不影响
            # 轮终态与事件面）。final_state 持有 light 三字段、ctx 暂存 decision 载荷。
            await self._collect_decision_divergence(ctx, final_state, turn_status=finish)
        if outcome is None:
            # 终态竞态落败（并发取消已收口）：跳过 done 发布，防双终态；竞态 winner
            # （canceled）不会产生 followups——已登记的保活窗口必须撤销，否则 SSE
            # 客户端白等满窗口再被静默关闭
            if followups_expected:
                self._bus.abandon_followups(ctx.turn_id)
            return
        # ADR-M3 终态沉淀（先于 done 发布——「轮终态即记忆终态」；失败不阻塞 done）。
        # 沉淀条件=有答案终态（completed/degraded；failed/无答案轮不沉淀——旧历史
        # 纳入口径等价）。
        await self._settle_thread_answer(
            ctx, answer_md=persisted_answer, spec_payload=ctx.spec_payload
        )
        _, duration_ms = outcome
        # D4 diagnostics 载体（api.md §7.2 done 可选键，沿 v1.32 可选键缺则省先例）：
        # final_state.errors 由 astream 循环 updates 帧经 _merge_graph_update 累积
        # （errors 键累积语义；主循环 :4150 带接线为评审修复轮 1 P1-1 补齐——此前
        # 裸覆盖下本注释「时序先验已实证满足」与实际代码矛盾）后才到达本发射点；
        # 安全聚合形态（白名单 code/stage 两键 + 聚合计数，turn_diagnostics 共享
        # 实现），无诊断不带键。_finish_degraded_with_error 等异常收束路径无
        # final_state 载荷（键可省=零诊断不携带）。M5 批次 2b：runner 层 PII 拦截
        # 诊断（memory_diagnostics）与图内 errors/vision 码合流同一聚合。
        done_business: dict[str, Any] = {
            "finish": finish,
            "degraded": degraded,
            "degraded_reason": degraded_reason,
            "duration_ms": duration_ms,
            "source_count": ctx.sources_count,
            "usage": usage,
        }
        # M7 批次 2（REQ-075/OQ-59，api.md §7.2 v1.63 可选键——无产物轮键可省不置
        # 空数组）：轮内 file_gen 产物聚合（ctx 顶层 updates 帧旁路捕获）→ 契约
        # ArtifactBrief 五键；**仅本构造点携带**——fallback/degraded/canceled 三个
        # done 构造点不带（OQ-60 统一成败：失败/取消轮零产物行）。
        file_gen_briefs = _file_gen_artifact_briefs(ctx.file_gen_artifacts)
        # travel 批次 4（钉定书 §八③）：trip 登记行并入同一 artifacts 面（travel 轮
        # 零 file_gen 产物、fast/deep 轮零 trip 产物——互斥面合并零碰撞）
        travel_briefs = _travel_artifact_briefs(ctx.travel_artifacts)
        artifact_briefs = [*file_gen_briefs, *travel_briefs]
        if artifact_briefs:
            done_business["artifacts"] = artifact_briefs
        # M5 批次 2b（memory-api.md §5.1 / api.md §7.2 v1.32 冻结形态；发布点沿 2a
        # settle 先例=_persist_terminal 后 done 前）：memory_saved=int 仅 >0 出现；
        # memory_pii_rejected=boolean 恒 true 仅拦截轮出现（互补——拦截轮
        # memory_saved 不出现）；无痕轮 save_explicit 第 0 道门丢弃→两键恒不出现。
        if ctx.memory_saved > 0:
            done_business["memory_saved"] = ctx.memory_saved
        if ctx.memory_pii_rejected:
            done_business["memory_pii_rejected"] = True
        # M4 批次 3：runner 层 vision 诊断（契约三码）与图内 errors 合流同一聚合；
        # M5 批次 2b：runner 层 PII 拦截诊断（memory_diagnostics）并入同面
        # （aggregate_diagnostics 非 list 防御跳过——图侧畸形值不影响 vision 码）
        raw_state_errors = final_state.get("errors")
        raw_state_errors = raw_state_errors if isinstance(raw_state_errors, list) else []
        diagnostics = aggregate_diagnostics(
            [*raw_state_errors, *ctx.vision_diagnostics, *ctx.memory_diagnostics]
        )
        if diagnostics:
            done_business["diagnostics"] = diagnostics
        # B23/REQ-070（v1.52）：思考链聚合帧 flush——恒早于 done（序列不变量）
        await self._flush_thinking_aggregates(ctx)
        await self._publish_and_persist(ctx, "done", done_business)
        self._nudge_thread(ctx.thread_id)  # 先放行同线程排队轮（followups 不挡队列）
        if followups_expected and persisted_answer is not None:
            await self._run_followups(
                ctx,
                answer_md=persisted_answer,
                settings=followups_settings,
                final_state=final_state,
            )

    async def _run_followups(
        self,
        ctx: _RunContext,
        *,
        answer_md: str,
        settings: FollowupsSettings,
        final_state: dict[str, Any],
    ) -> None:
        """图外钩子（ADR-011：非图节点、不入两图拓扑）：done 之后生成 → 落库 → 发事件。

        不变式（api.md §7.2 / data-model §1.3）：
        - **先落 turns.followups（短事务）再发布 followups 事件**——「事件到达时 2.5
          已可对账」；
        - 生成失败/超时（`generate_timeout_ms`）→ 静默：不发事件、不落库、不发 error
          （generate_followups 已内建静默与 WARN 留痕，此处零分支）；
        - 不入 turn_events（ADR-003 第 4 条落库子集不变）；usage/duration_ms 不含本段
          （生成在 done 之后，天然不计入 P50）。
        - **排队延迟（2026-12-06 用户裁决）**：先 `_defer_followups()` 让行同线程下一轮
          rewrite 的本地 light 模型槽，再生成——时机换吞吐；延迟在 try 外，取消/异常
          照旧不外泄（延迟本身不产生事件面）。
        """
        await _defer_followups()
        fused = final_state.get("fused") or ctx.fused  # regenerate 轮 final_state 无 fused
        sources = [
            {"url": item.get("url"), "title": item.get("title")}
            for item in (fused if isinstance(fused, list) else [])
            if isinstance(item, Mapping)
        ][:FOLLOWUPS_SOURCES_MAX]
        try:
            items = await generate_followups(
                query=ctx.query,
                answer=answer_md,
                sources=sources,
                settings=settings,
                query_lang=ctx.query_lang,
                mapping=ctx.mapping_payload,
            )
            if not items:
                # 静默放弃（含空列表防御）：提前收口保活窗口（api.md §7.1「生成已静默
                # 放弃 → 静默关闭」——客户端不必白等满窗口）
                self._bus.abandon_followups(ctx.turn_id)
                return
            if not await self._persist_followups(ctx.turn_id, items):
                # 落库失败/轮行已消失：不发事件（先落库后发布不变式不可破）+ 撤销窗口
                # （与 None/异常路径同口径——事件永不到来，不能让客户端白等满 ≤10s）
                self._bus.abandon_followups(ctx.turn_id)
                return
            await self._publish_only(ctx, "followups", {"items": items})
        except Exception as exc:  # noqa: BLE001 —— 增强层铁律：任何失败都不外泄、不打断主链路
            AgentLog(
                message=(
                    "followups 钩子异常（静默放弃，主链路已 done）："
                    f"{type(exc).__name__}: {str(exc)[:200]}"
                ),
                graph="turn_runner",
            ).warning()
            self._bus.abandon_followups(ctx.turn_id)

    async def _persist_followups(self, turn_id: str, items: list[str]) -> bool:
        """回填 turns.followups（短事务；TurnRunner 事务例外同口径：写入即 commit）。"""
        async with self._session_factory() as session:
            row = await session.get(Turn, uuid.UUID(turn_id))
            if row is None:
                AgentLog(
                    message="followups 回填跳过：轮行不存在", graph="turn_runner"
                ).warning()
                return False
            row.followups = items
            await session.commit()
            return True

    @staticmethod
    def _log_search_strategy(
        ctx: _RunContext, final_state: dict[str, Any], *, degraded: bool
    ) -> None:
        """轮末检索策略留痕（v1.44 B9⑤ / ARCH §6.6 v1.44「按策略分桶」）。

        **为什么不在 trace metadata 里**（如实注记，避免后人误加）：Langfuse 轮级
        trace 属性只能在根 run 创建时写入（`CallbackHandler` 启动时读
        `RunnableConfig.metadata`），而 `search_strategy` 由图内 rewrite 判定、晚于
        trace 创建；v4 events_only 部署下 `trace-create` 事后 upsert 被拒收（2026-11-14
        探针实证：`/api/public/ingestion` 仅收 score 事件，`/api/public/traces/{id}`
        返回 404）。可落地的观测面两条：
        ① synthesis 生成 span 的 metadata（`synthesis._with_strategy_metadata`——
           M4 可在 generation 维度按策略过滤）；
        ② `stage(rewrite,done).extra={"strategy":…}` 随 turn_events 落库并重建进
           api.md §2.5 `stages[].extra`（direct 轮型判定事实源）。
        本处补结构化日志，作为轮级（同 trace_id=turn_id）的第三条可检索留痕。
        """
        strategy = final_state.get("search_strategy")
        if not isinstance(strategy, str):
            return  # 非 fast 轮（deep 不产出 search_strategy）：零留痕零噪音
        query_type = final_state.get("query_type")
        AgentLog(
            message=(
                f"轮次检索策略：strategy={strategy} query_type={query_type} "
                f"source_count={ctx.sources_count} degraded={degraded}"
            ),
            graph="turn_runner",
        ).info()

    @staticmethod
    def _log_safety(final_state: dict[str, Any]) -> None:
        """轮末安全留痕（B13，沿 _log_search_strategy 先例）：完成轮记 safety 摘要。

        键位=图内安全通道写入 final_state 的 `safety_category`/`safety_action`
        （未启用/未命中轮零产出 → 零留痕零噪音，同 _log_search_strategy 非 fast 轮
        早退口径）。拒绝轮不走本函数——layer/category 在 _execute_turn 的
        ContentRejectedError 分支内留痕。日志仅含枚举类摘要（category/action），
        无 query/答案原文——PII 防泄漏口径全局一致。
        """
        category = final_state.get("safety_category")
        action = final_state.get("safety_action")
        if category is None and action is None:
            return  # 安全通道未参与本轮：零留痕零噪音
        AgentLog(
            message=f"轮次安全摘要：category={category} action={action}",
            graph="turn_runner",
        ).info()

    async def _finish_canceled(
        self,
        turn_id: str,
        thread_id: str,
        *,
        reason: str,
        source_count: int = 0,
        stages: list[dict[str, Any]] | None = None,
        merge_stages: bool = False,
        duration_offset_ms: int = 0,
        query_type: str | None = None,
        thinking_segments: list[dict[str, Any]] | None = None,
    ) -> None:
        """canceled 收尾：queued 轮立即出队（user）与运行中轮节点边界收尾（superseded/
        rolled_back/user）共用；保留已产出（sources 已随事件即时落库）。

        `merge_stages=True`（regenerate 取消路径）：保留原 stages 并追加本次段
        （§2.12「regenerate 期间可取消」——时间线不因取消丢失历史），duration_ms
        不覆写。`duration_offset_ms`（评审 medium#2/F2）：带审批轮的 canceled 终态
        同样扣除 awaiting 时长（api.md §2.5 扣除口径不限 completed）。
        `query_type`（终验 P2）：流中取消（rewrite/planner 已完成）由调用方传入；
        无 state 的取消路径（queued/awaiting/regenerate）缺省 None=不改列值。
        `thinking_segments`（B23/REQ-070 v1.52）：已收口阶段段思考链——取消轮同样在
        done 前 flush 聚合帧（未收口段无 stages 条目、不产聚合帧，见
        `_finalize_thinking_segment`）。

        **P2-3（批次 2b §11 清偿，2026-12-05 用户裁定）**：canceled-with-answer 打断
        轮**恢复纳入短期记忆沉淀**（旧 history 口径含 canceled 有答案轮——ADR-M3 机制
        迁移时被排除，本批恢复纳入；`merge_stages=True` 的 regenerate 取消路径除外
        ——该轮原答案在原 completed 轮已沉淀、追加=历史窗重复条目）。failed/无答案
        轮仍不沉淀（`_settle_thread_answer` docstring 口径同步修正——原「等价旧纳入
        口径」表述随本恢复废止）。
        """
        ctx_like = _RunContext(turn_id=turn_id, thread_id=thread_id)
        outcome = await self._persist_terminal(
            turn_id,
            status="canceled",
            cancel_reason=reason,
            stages=stages or [],
            merge_stages=merge_stages,
            preserve_duration=merge_stages,
            duration_offset_ms=duration_offset_ms,
            query_type=query_type,
        )
        if outcome is None:
            return  # 终态竞态落败（图收尾已完成）：跳过 done 发布，防双终态
        _, duration_ms = outcome
        # P2-3：canceled-with-answer 沉淀（先于 done——「轮终态即记忆终态」时序同
        # _finish_completed；读回 answer_md 短事务只读一次；增强层失败 WARN 不阻塞）。
        # 仅 fresh 轮取消路径（merge_stages=False）；spec 快照取当前态（脱敏管道输入，
        # OQ-11 轮内快照语义对已取消轮不适用——读当前快照沿控制面同款口径）。
        if not merge_stages:
            try:
                canceled_turn = await self._load_turn(turn_id)
                canceled_answer = (
                    str(canceled_turn.answer_md)
                    if canceled_turn is not None and canceled_turn.answer_md
                    else ""
                )
                if canceled_answer.strip():
                    await self._settle_thread_answer(
                        ctx_like,
                        answer_md=canceled_answer,
                        spec_payload=self._capture_spec_payload(),
                    )
            except Exception as exc:  # noqa: BLE001 —— 增强层降级（不阻塞 canceled 收尾）
                AgentLog(
                    message=(
                        "canceled-with-answer 沉淀前置读回失败（跳过沉淀，不阻塞收尾）："
                        f"{type(exc).__name__}: {str(exc)[:200]}"
                    ),
                    graph="turn_runner",
                ).warning()
        if thinking_segments:
            await self._flush_thinking_segments(ctx_like, thinking_segments)
        await self._publish_and_persist(
            ctx_like,
            "done",
            {
                "finish": "canceled",
                "degraded": False,
                "degraded_reason": None,
                "duration_ms": duration_ms,
                "source_count": source_count,
                "usage": {},
                "cancel_reason": reason,
            },
        )

    async def _finish_synthesis_fallback(
        self,
        ctx: _RunContext,
        fallback: SynthesisFallback,
        *,
        query_type: str | None = None,
    ) -> None:
        """synthesis 兜底收束（v1.59 增量 A，api.md §7.4 兜底收束形态）。

        语义：**零 error 事件**——节点已完成兜底产出（digest / partial）并经 stage extra
        留痕，此处只落终态：
        - `turns.status=degraded` + `answer_md=兜底全文`（digest=来源速览 markdown /
          partial=句界清理后的部分正文——**部分正文持久化**，刷新不丢）；
        - `done(finish=degraded, degraded=True, degraded_reason=null, source_count 沿轮累计)`
          ——degraded_reason 枚举（timeout/budget/source_failure）零扩容，兜底轮不属任一
          语义（ARCH §6.2 二分口径；误置 source_failure 会把来源完好的轮标成「研究未完成」）；
        - regenerate 口径同失败收束：stages 追加 / duration_ms 不覆写 / 清旧 error
          （最新一次 done 判读——兜底轮无错误，旧错误卡不再与答案并现）；
        - 引用映射持久化面（2026-11-21 终审 P3 兑现）：信号随带供给面 fused 时
          （parented fast 轮）经 `_persist_supply_appends` 补建父轮扩展卡 sources 行
          ——partial 正文保留的 [N+1..] 与落库 ref_no 恒等、done.source_count 同步；
          零 SSE 事件面变更（同成功路径）；其余形态（非父轮/deep/regenerate）该值
          为 None → 零写入。
        - 观测（ARCH §6.6 v1.59 兜底观测条②）：轮末 AgentLog 结构化字段（fallback kind /
          终局失败类别 / 物理尝试次数 / partial 字符数 / digest 来源条数）。
        - followups 不触发（`should_generate_followups` 仅 status=completed——degraded 轮
          不产增强面，沿既有口径）。
        - `query_type`（v1.24 落痕）：有 final_state 的收尾面传入（_query_type_or_none
          过滤后的题型）；regenerate/组装段异常形态缺省 None → 不改列值。
        """
        kind = fallback.kind
        AgentLog(
            message=(
                f"轮次兜底收束：fallback={kind} failure={fallback.failure} "
                f"attempts={fallback.attempts} partial_chars="
                f"{len(fallback.answer_md) if kind == 'synthesis_partial' else 0} "
                f"digest_sources="
                f"{fallback.source_count if kind == 'synthesis_digest' else 0}"
            ),
            graph="turn_runner",
        ).warning()
        usage = ctx.usage_collector.total() if ctx.usage_collector is not None else {}
        outcome = await self._persist_terminal(
            ctx.turn_id,
            status="degraded",
            answer_md=fallback.answer_md,
            stages=ctx.stages,
            degraded_reason=None,
            merge_stages=ctx.regenerate or ctx.resumed,
            preserve_duration=ctx.regenerate,
            clear_error=ctx.regenerate,
            usage=usage,
            # 评审 medium#2/F2：兜底收束 degraded 终态同样扣除 awaiting 时长
            duration_offset_ms=ctx.awaiting_ms,
            query_type=query_type,
        )
        if outcome is None:
            return  # 终态竞态落败：winner 已发布终态事件，本方零事件退出
        _, duration_ms = outcome
        # 兜底收束的引用映射持久化面（2026-11-21 终审 P3）：parented 轮 partial 正文
        # 可保留合法父轮编号 [N+1..]，信号随带供给面 fused → 补建扩展卡 sources 行，
        # 与成功路径同判据（非父轮/deep/regenerate 为 None → 零写入）。置于终态竞态
        # 判定之后：竞态落败轮已有 winner 收尾，不为其补行。
        await self._persist_supply_appends(ctx, fallback.fused)
        # ADR-M3 终态沉淀（兜底 degraded 轮同样有答案——旧历史纳入口径 degraded+answer
        # 纳入，等价延续；regenerate 微图同过本函数=替换语义，非追加——评审 P1-2）
        await self._settle_thread_answer(
            ctx, answer_md=fallback.answer_md, spec_payload=ctx.spec_payload
        )
        # B23/REQ-070（v1.52）：思考链聚合帧 flush（恒早于 done）
        await self._flush_thinking_aggregates(ctx)
        fallback_done: dict[str, Any] = {
            "finish": "degraded",
            "degraded": True,
            "degraded_reason": None,
            "duration_ms": duration_ms,
            "source_count": ctx.sources_count,
            "usage": usage,
        }
        # M5 批次 2b（memory-api.md §5.1；发布点沿 settle 先例）：兜底 degraded 轮的
        # rewrite 早已产出——显式写入计数照常投影（形态同 _finish_completed）
        if ctx.memory_saved > 0:
            fallback_done["memory_saved"] = ctx.memory_saved
        if ctx.memory_pii_rejected:
            fallback_done["memory_pii_rejected"] = True
        await self._publish_and_persist(ctx, "done", fallback_done)
        self._nudge_thread(ctx.thread_id)

    async def _finish_degraded_with_error(
        self,
        ctx: _RunContext,
        *,
        code: str,
        message: str,
        exc: Exception | None = None,
        degraded_reason: str | None = None,
        stage_key: str | None = None,
        query_type: str | None = None,
    ) -> None:
        """部分内容降级收束：error 事件 + turns.status=degraded + done(finish=degraded)。

        api.md §7.2 error 收束括注（v1.10 ⑥）：有部分内容（已收集 sources/部分答案）时
        error 后跟 done(finish=degraded)；终态条件落库先行（竞态落败方零事件退出）。
        `stage_key` 透传语义同 _fail_turn（403002 按契约派生，其余维持 None）。
        `query_type`（v1.24 落痕）：有 final_state 的收尾面传入；None=不改列值。
        """
        AgentLog(message=f"轮次降级收束：{message}", graph="turn_runner").error(exc)
        error_payload: dict[str, Any] = {
            "code": code,
            "message": message,
            "stage_key": stage_key,
        }
        outcome = await self._persist_terminal(
            ctx.turn_id,
            status="degraded",
            error=error_payload,
            stages=ctx.stages,
            degraded_reason=degraded_reason,
            # regenerate 再失败：stages 追加 / duration_ms 不覆写（§2.12 v1.25 起再失败
            # 走兜底产出收束；本分支为防御路径，stages/duration 口径不变）
            merge_stages=ctx.regenerate or ctx.resumed,
            preserve_duration=ctx.regenerate,
            # 评审 medium#2/F2：degraded 终态同样扣除 awaiting 时长（计入 P90 抽样
            # 与 degraded 占比——口径失真面）
            duration_offset_ms=ctx.awaiting_ms,
            query_type=query_type,
        )
        if outcome is None:
            return
        _, duration_ms = outcome
        # B23/REQ-070（v1.52）：思考链聚合帧 flush（恒早于 error/done）
        await self._flush_thinking_aggregates(ctx)
        await self._publish_and_persist(ctx, "error", error_payload)
        degraded_done: dict[str, Any] = {
            "finish": "degraded",
            "degraded": True,
            "degraded_reason": degraded_reason,
            "duration_ms": duration_ms,
            "source_count": ctx.sources_count,
            "usage": {},
        }
        # M5 批次 2b（§5.1）：该路径 rewrite/planner 早已产出——指令若已同步写入，
        # 计数照常投影（形态同 _finish_completed；发布点=done 前）
        if ctx.memory_saved > 0:
            degraded_done["memory_saved"] = ctx.memory_saved
        if ctx.memory_pii_rejected:
            degraded_done["memory_pii_rejected"] = True
        await self._publish_and_persist(ctx, "done", degraded_done)
        self._nudge_thread(ctx.thread_id)

    # ---- 调度循环（BackgroundTask 入口：commit 后触发；DB 为事实源 + event 加速）----

    async def schedule_turn(self, turn_id: str) -> None:
        """调度单轮：queued/pending 轮等待启动条件 → 推进 running → 执行图。

        - 启动条件（每线程同时一轮）：无其他 ACTIVE 轮（pending/running）且次序
          约束满足——常规为 queued FIFO（更早提交者先行）；interrupt/rollback 的
          新轮为抢占轮（裁决 A，2026-11-08）：被打断轮 canceled 后插队启动
          （「不经排队」），既有 queued 轮顺延到抢占轮终态之后（_can_start/
          _persist_terminal 消费与清除 _preempt_turns 标记）；
        - 终态/cancel 掉的轮 → 直接返回（进程重启后 BackgroundTask 不复跑，
          孤儿轮清理钩子兜底——queued/running 已置 failed）；
        - 抢占标记兜底清除（评审 P2）：行读不到 = 登记后请求事务回滚（行永不出现，
          终态收尾点 _persist_terminal 永不到达）或行已终态（收尾点已过期）——
          早退前清掉指向本轮的标记，避免同线程既有 queued 轮被永久阻塞。
        """
        # B22：awaiting 打断收口的 SSE 延发 flush（本任务=POST 响应后执行=请求
        # 事务已提交——「先落库后发布」不变式的提交后窗口，评审 high#1）
        await self._flush_deferred_awaiting_sse()
        while True:
            row = await self._load_turn(turn_id)
            if row is None:
                self._forget_preempt_turn(turn_id)
                return
            if row.status in FINAL_STATUSES:
                self._forget_preempt_turn(turn_id)
                return
            if row.status == "running":
                await self._execute_turn(row)
                return
            if await self._can_start(row):
                if not await self._promote_running(turn_id):
                    return  # 推进落败（已终态——如 queued 取消竞态收口）：不执行
                row.status = "running"
                await self._execute_turn(row)
                return
            await self._wait_thread_change(str(row.thread_id))

    async def _load_turn(self, turn_id: str) -> Any:
        async with self._session_factory() as session:
            return await session.get(Turn, uuid.UUID(turn_id))

    async def _persist_query_lang(self, turn_id: str, query_lang: str) -> None:
        """query_lang 落 turns 列（图启动前短事务；§2.5 事实源——列注释「TurnRunner 注入」）。"""
        async with self._session_factory() as session:
            row = await session.get(Turn, uuid.UUID(turn_id))
            if row is not None and row.query_lang != query_lang:
                row.query_lang = query_lang
                await session.commit()

    async def _load_turn_image_rows(self, turn_id: str) -> list[Any]:
        """该轮附图行单查（M4 批次 3 前置步骤①——恒查一次，短事务一次往返；
        唯一前缀索引在位，无行即零 vision 路径=G3 无图轮逐字节）。

        走 execute+result.scalars 形态而非 session.scalars：TurnRunner 短事务的
        最小假体会话（test_first_stage/test_review_fixes，规格存量测试零改动约束）
        仅实现 execute 与 get——此形态两面兼容；查询全参数绑定（SQLAlchemy
        表达式构造，零字符串拼接）。"""
        async with self._session_factory() as session:
            result = await session.execute(
                select(TurnImage)
                .where(TurnImage.turn_id == uuid.UUID(turn_id))
                .order_by(TurnImage.position.asc())
            )
            return list(result.scalars().all())

    async def _persist_vision_note(self, turn_id: str, block: str) -> None:
        """vision_note 成品块落库（短事务 UPDATE——_persist_query_lang 先例同款）。

        落库值=包裹后成品块（F8：注入链在前置步骤完成，读回路径零二次处理）；
        本列即 F4 零重复调用守卫判据（已落库即跳过——resume/regenerate/队列晋升
        重入一律读回不重转写）。"""
        async with self._session_factory() as session:
            row = await session.get(Turn, uuid.UUID(turn_id))
            if row is None:
                return
            row.vision_note = block
            await session.commit()

    async def _run_vision_prestep(
        self,
        ctx: _RunContext,
        turn: Any,
        initial_state: dict[str, Any],
        query_lang: str,
    ) -> bool:
        """附图轮图外前置步骤（M4 批次 3，REQ-025——F2 钉死位置：首 stage 发布后、
        astream 前；转写服务内全吸收失败不抛出不置 degraded，按无图轮继续）。

        判定序（规格 §4.5 伪码逐字）：
        ① `spec.vision.enabled=false`（F18 缺省 False）→ errors[] vision_disabled
           一次，按无图轮继续（图已落 MinIO/登记行不受影响）；
        ② 视觉转写（单次多图调用）→ 注入链成品块（过滤→转义→包裹，F8）；
        ③ **取消竞态守卫（F6）**：落库前再 pop 一次取消标志——命中直接
           _finish_canceled（note 不落库、initial_state 不落键、不进图——零下游
           白付；转写耗时已发生计入 wall）；
        ④ 成功非空 → 短事务落成品块 + state 注入 + 三键载体；失败 → errors[]
           vision_failed；过滤命中（block 空串）→ errors[] vision_note_blocked。

        返回 False=轮已收尾（取消竞态），调用方直接 return；其余恒 True。
        意外异常（非转写面）沿组装段异常收口 _fail_turn（调用方 try 面既有语义）。
        """
        turn_id = ctx.turn_id
        thread_id = ctx.thread_id
        vision_cfg = vision_service.load_vision_config(ctx.spec_payload)
        if not vision_cfg.enabled:
            _record_vision_diagnostic(ctx, "vision_disabled")
            AgentLog(
                message="vision 转写跳过：spec.vision.enabled=false（按无图轮继续，附图对象不受影响）",
                graph="turn_runner",
            ).info()
            return True
        outcome = await vision_service.transcribe_turn_images(
            user_id=str(ctx.user_id or ""),
            turn_id=turn_id,
            spec=ctx.spec_payload,
            mapping=ctx.mapping_payload,
            query_lang=query_lang,
        )
        # F8：注入链（过滤→转义→包裹）由 runner 前置步骤消费 outcome 后执行——
        # state.vision_note 注入并落库的都是包裹后的成品块
        block = await build_vision_note_block(outcome.note, spec=ctx.spec_payload)
        reason = self._cancel_flags.pop(turn_id, None)  # F6：落库前再 pop 一次
        if reason is not None:
            await self._finish_canceled(
                turn_id,
                thread_id,
                reason=reason,
                source_count=0,
                stages=ctx.stages,
                # 阶段 2 恢复轮（§4.5 F4 重转写窗口取消）同样扣除 awaiting 时段
                # （api.md §2.5 扣除口径不限 completed；同口径 :4126/:4502/:4554）
                duration_offset_ms=ctx.awaiting_ms,
                thinking_segments=ctx.thinking_segments,
            )
            self._nudge_thread(thread_id)
            return False
        if outcome.note and block:
            await self._persist_vision_note(turn_id, block)
            initial_state["vision_note"] = block
            carrier = {
                "image_count": outcome.images,
                "note_chars": len(block),
                "ms": outcome.ms,
            }
            ctx.vision_extra = dict(carrier)
            ctx.vision_timing = dict(carrier)
            AgentLog(
                message=(
                    f"vision 转写完成：images={outcome.images} "
                    f"note_chars={len(block)} ms={outcome.ms} "
                    f"failed_images={outcome.failed_images}"
                ),
                graph="turn_runner",
            ).info()
        elif outcome.failed:
            _record_vision_diagnostic(ctx, "vision_failed")
            AgentLog(
                message=(
                    "vision 转写失败（不置 degraded，按无图轮继续）："
                    f"reason_code={outcome.reason_code} images={outcome.images}"
                ),
                graph="turn_runner",
            ).warning()
        elif not block:
            # 转写成功但注入过滤命中 → 成品块空串=整体丢弃（T12 独立码）
            _record_vision_diagnostic(ctx, "vision_note_blocked")
            AgentLog(
                message="vision note 注入拦截（injection 过滤命中，整体丢弃不注入）",
                graph="turn_runner",
            ).warning()
        return True

    async def _load_prior_messages(self, thread_id: str) -> list[Any]:
        """线程短期记忆读回（ADR-M3）：checkpointer 里该 thread 的 messages 通道值。

        仅 decision 分歧采集（shadow_collect 开启的采样轮）需要**同形回放快照**时调用
        （gated——缺省关，热路径零额外 checkpoint 读）；常规轮的历史供给完全在图内
        （子图投影自主图壳通道取窗口），TurnRunner 不预读。
        返回 [] 当 checkpointer 未装配/线程无 checkpoint（首轮）。
        """
        provider = self._checkpointer_provider
        if provider is None:
            return []
        try:
            checkpointer = await provider()
        except Exception:  # noqa: BLE001 —— 增强层：读回失败=空历史，不影响主链路
            return []
        if checkpointer is None:
            return []
        try:
            snapshot = await self._graph.aget_state(
                {
                    "configurable": {
                        "thread_id": thread_id,
                        "checkpoint_ns": "",
                        CONFIG_KEY_CHECKPOINTER: checkpointer,
                    }
                }
            )
        except Exception:  # noqa: BLE001 —— 同上（首轮无 checkpoint 亦走此路径）
            return []
        values = getattr(snapshot, "values", None) if snapshot is not None else None
        messages = values.get("messages") if isinstance(values, dict) else None
        return messages if isinstance(messages, list) else []

    async def _settle_thread_answer(
        self, ctx: "_RunContext", *, answer_md: Any, spec_payload: Any
    ) -> None:
        """终态沉淀（ADR-M3）：有答案终态把 `AIMessage(answer_head ≤500 chars)` 写回
        checkpointer messages 通道（跨轮短期记忆的「答」侧；「问」侧=本轮入口注入的
        HumanMessage）。

        - 调用面：completed/degraded（含 synthesis 兜底）有答案终态 + **canceled
          with-answer 打断轮（批次 2b P2-3 恢复纳入——2026-12-05 用户裁定，旧 history
          口径本就含 canceled 有答案轮；「机制迁移不改语义原则」的回归修正）**；
          failed/无答案轮不沉淀（旧历史纳入口径「failed/无答案轮不产 a_head」维持，
          该半句的「等价」表述随 canceled 恢复纳入而废止）；regenerate 微图不借
          checkpointer（调用面不达；regenerate 期间取消轮不重复沉淀——原答案已在原
          completed 轮沉淀）；resume 轮正常沉淀（阶段 2 完成面）。
        - 脱敏：与历史行集同一管道（messages 即历史载体——PII 出域缺口修复语义在
          沉淀入口延续；safety 关（kill switch）原样直通）。
        - 失败语义=增强层（memory-api §0）：任何异常 WARN 后返回，不影响轮终态与
          事件面——宁漏一轮沉淀不可拖垮主链路。
        - incognito 轮**照常沉淀与读取**（预裁决：无痕只关长期记忆域——§0a「无痕轮
          问答主链路完全不变」+IncognitoBanner 文案「个人记忆」=长期记忆域；现行
          history 注入对无痕轮也不过滤=机制迁移不改语义）。
        """
        provider = self._checkpointer_provider
        if provider is None or not isinstance(answer_md, str) or not answer_md.strip():
            return
        try:
            checkpointer = await provider()
        except Exception as exc:  # noqa: BLE001 —— 增强层降级（WARN 不阻塞）
            AgentLog(
                message=(
                    f"短期记忆沉淀跳过（checkpointer 装配失败）：{type(exc).__name__}"
                ),
                graph="turn_runner",
            ).warning()
            return
        if checkpointer is None:
            return
        safety_cfg = load_safety_config(spec_payload)
        text = str(answer_md).strip()
        if safety_cfg is not None:
            text = sanitize(text, detect_pii(text))
        settle_messages: list[Any] = [
            AIMessage(content=text[:ADR_M3_ANSWER_HEAD_CHARS])
        ]
        if ctx.regenerate:
            # regenerate 替换语义（评审 P1-2）：定位本轮原 HumanMessage 配对的旧答案
            # （RemoveMessage 删除）+ 新 AIMessage 同位追加——绝不追加成第三条（否则
            # 历史窗 _completed_pairs 取首个 AI=被用户否决的旧答案、再生答案成孤儿，
            # 跨轮短期记忆在 regenerate 后永久失真）。读回失败→降级为追加形态
            # （更新里无 RemoveMessage 也能配对到新答案……不成对时按孤儿兜底，
            # 不阻塞终态）。
            try:
                snapshot = await self._graph.aget_state(
                    {
                        "configurable": {
                            "thread_id": ctx.thread_id,
                            "checkpoint_ns": "",
                            CONFIG_KEY_CHECKPOINTER: checkpointer,
                        }
                    }
                )
                existing = (
                    snapshot.values.get("messages")
                    if snapshot is not None and isinstance(snapshot.values, dict)
                    else None
                )
                if isinstance(existing, list):
                    last_human_index: int | None = None
                    for index, message in enumerate(existing):
                        if isinstance(message, HumanMessage):
                            last_human_index = index
                    if last_human_index is not None:
                        settle_messages = [
                            RemoveMessage(id=getattr(m, "id"))
                            for m in existing[last_human_index + 1:]
                            if isinstance(m, AIMessage) and getattr(m, "id", None)
                        ] + settle_messages
            except Exception as exc:  # noqa: BLE001 —— 增强层降级（WARN 不阻塞）
                AgentLog(
                    message=(
                        "regenerate 沉淀替换定位失败（降级追加形态）："
                        f"{type(exc).__name__}: {str(exc)[:200]}"
                    ),
                    graph="turn_runner",
                ).warning()
        try:
            await self._graph.aupdate_state(
                {
                    "configurable": {
                        "thread_id": ctx.thread_id,
                        "checkpoint_ns": "",
                        CONFIG_KEY_CHECKPOINTER: checkpointer,
                    }
                },
                {"messages": settle_messages},
            )
        except Exception as exc:  # noqa: BLE001 —— 增强层降级（WARN 不阻塞）
            AgentLog(
                message=(
                    "短期记忆沉淀失败（不阻塞轮终态）："
                    f"{type(exc).__name__}: {str(exc)[:200]}"
                ),
                graph="turn_runner",
            ).warning()

    # ---- M5 批次 2b：记忆注入钩子与显式写入（memory-api.md §2/§3.1）----

    def _default_memory_service_factory(self) -> Any:
        """生产装配（memory_service 唯一 store 入口，ADR-M2）：async 上下文管理器
        yield MemoryService——store 取 dependencies.get_store 单例、session 取
        self._session_factory 短事务（TurnRunner 例外先例：退出时 commit——service
        只 flush 的缺省纪律在 TurnRunner 短事务面放开，_persist_terminal 同款）。
        get_store 未启动 fail-fast RuntimeError → 调用方按 REQ-035 增强层降级 WARN。"""

        @asynccontextmanager
        async def _cm():
            from app.dependencies import get_store

            store = get_store()
            async with self._session_factory() as session:
                yield MemoryService(session, store)
                await session.commit()

        return _cm()

    async def _apply_memory_injection(
        self, ctx: "_RunContext", turn: Any, initial_state: dict[str, Any]
    ) -> "InjectionPack":
        """图启动前记忆注入（memory-api.md §2 时序；M6 批次 6 起调用点=首 stage
        发布**前**——§5.2 memory 事件「注入完成后、首个 stage 事件之前」时序钉定，
        注入检索 P50≈170ms 在 ARCH §4.3「首个 stage ≤1s」预算内；resume 轮同样
        执行）。返回 InjectionPack（空 pack=无命中/无痕/降级——memory 事件与
        turns.memory_hits 投影的统一出口）。

        门控顺序（§0a 矩阵第 1 行 + §2 定稿）：**incognito=true → 直接跳过**（不调
        service、连 settings 查询都不发生——无痕优先短路）→ memory_enabled=false →
        跳过（service 层门）→ 否则 pack_injection（OQ-46 v1 dense 通道：asearch
        validity=current 池 → score_eff=relevance×importance×confidence×decay 逐条
        → inject_min_score 过滤 → inject_top_k+max_inject_tokens 双帽；通道分流
        source/language/region→memory_hints、style/interest/fact→memory_block；
        <memory_context> 半信任包裹成品）。

        降级原则（§0/REQ-035）：store 未装配/检索失败 → 本轮不注入 + WARN（不产生
        SSE error，主链路永不为记忆让路）。空 pack（无命中/store 空）→ 零覆盖：
        initial_state 仅含下方逐轮重置的空值（提示词渲染空串=现状逐字节 G3）。
        """
        # 逐轮重置（MainState 跨轮持久通道——前轮记忆块不得泄漏进后轮；空值渲染=
        # 无记忆轮现状逐字节）
        ctx.memory_inventory = None
        ctx.memory_inventory_rewritten = False
        ctx.memory_regular_hit_ids = set()
        initial_state["memory_hints"] = []
        initial_state["memory_block"] = ""
        initial_state["memory_inventory_block"] = ""
        initial_state["memory_inventory_hits"] = []
        initial_state["memory_directive"] = None
        # 第 0 道门：无痕轮整段跳过（§0a——不 embed 不检索不读 settings；连
        # pack_injection 都不调）
        if getattr(turn, "incognito", False):
            AgentLog(
                message=f"无痕轮记忆注入整段跳过（§0a 短路）：turn_id={ctx.turn_id}",
                graph="turn_runner",
            ).info()
            return InjectionPack()
        pack = await self._pack_memory(ctx, turn)
        ctx.memory_regular_hit_ids = {
            str(hit.get("memory_id"))
            for hit in pack.hits
            if isinstance(hit, Mapping) and hit.get("memory_id")
        }
        if pack.memory_hints:
            initial_state["memory_hints"] = list(pack.memory_hints)
        if pack.memory_block:
            initial_state["memory_block"] = pack.memory_block
        # 盘点全量注入候选期（v1.13）：sidecar 两键随 initial_state 入图；常规
        # pack/事件/首写不动（图内换入判据在 synthesis 入口 resolve_memory_block）
        if pack.inventory is not None:
            ctx.memory_inventory = pack.inventory
            if pack.inventory.memory_block:
                initial_state["memory_inventory_block"] = pack.inventory.memory_block
            initial_state["memory_inventory_hits"] = list(pack.inventory.hits)
        return pack

    async def _pack_memory(self, ctx: "_RunContext", turn: Any) -> "InjectionPack":
        """pack_injection 调用包络（工厂装配 + 异常降级 WARN 返回空 pack）。

        无痕轮由调用方前置短路（本方法不感知 incognito；regenerate 候选助手同用
        本包络——失败仅 WARN，REQ-035 主链路永不为记忆让路）。
        """
        factory = self._memory_service_factory or self._default_memory_service_factory
        # deep 轮不消费盘点块（无 search_strategy）——规格外剔除 inventory 子节：
        # 不付全量读取、不写 sidecar（常规 pack 不受影响；ctx.spec_payload 原快照
        # 不被改动）
        spec_payload = dict(ctx.spec_payload)
        if is_deep_mode(getattr(turn, "mode", "")):
            memory_node = spec_payload.get("memory")
            if isinstance(memory_node, Mapping) and "inventory" in memory_node:
                sanitized_memory = dict(memory_node)
                sanitized_memory.pop("inventory", None)
                spec_payload["memory"] = sanitized_memory
        try:
            async with factory() as service:
                return await service.pack_injection(
                    user_id=str(turn.user_id),
                    query=str(turn.query),
                    incognito=False,
                    spec_payload=spec_payload,
                )
        except Exception as exc:  # noqa: BLE001 —— 增强层降级（REQ-035，不阻塞主链路）
            AgentLog(
                message=(
                    "记忆注入失败——本轮不注入（降级，不产生 SSE error）："
                    f"{type(exc).__name__}: {str(exc)[:200]}"
                ),
                graph="turn_runner",
            ).warning()
            return InjectionPack()

    async def _emit_memory_hit_event(
        self, ctx: "_RunContext", turn: Any, pack: "InjectionPack"
    ) -> None:
        """SSE memory 事件 + turns.memory_hits 落库（M6 批次 6，REQ-040；§5.2）。

        - **无痕轮绝不发送**（§0a 矩阵：无注入即无命中；memory_hits 恒空形态——
          api.md §2.5 逐字 ``{"profile_used": false, "items": []}``）；
        - 无命中且未用 profile 不发本事件（前端不渲染空区块，对齐 images 事件先例），
          但 memory_hits 列仍写空形态（注入完成即写一次的统一出口）；
        - payload face={items[{memory_id,text_head,category,channel,score}],
          profile_used, truncated}；列形态 truncated 仅 true 时出现（键可省口径）；
        - 落库=turn_events(event_type="memory") 同 seq 短事务（_publish_and_persist
          承载）+ turns.memory_hits 单列短事务写（_persist_memory_hits——注入完成
          即写一次，不再变化；终态 2.5 返回）；
        - usage 回写（MB4 交付面，memory-api.md §2 P1 行）：命中即触点回写
          usage_count/last_accessed_at（_writeback_memory_usage——失败忽略，
          无痕轮无此步）；
        - 降级：列写入失败仅 WARN（增强层——不阻塞轮；2.5 投影缺失回落空形态）。
        """
        hits: dict[str, Any] = {
            "profile_used": bool(pack.profile_used),
            "items": list(pack.hits),
        }
        if pack.truncated:
            hits["truncated"] = True
        try:
            await self._persist_memory_hits(ctx.turn_id, hits)
        except Exception as exc:  # noqa: BLE001 —— 增强层降级（2.5 投影回落空形态）
            AgentLog(
                message=(
                    f"turns.memory_hits 落库失败（降级，不阻塞轮）：{type(exc).__name__}"
                ),
                graph="turn_runner",
            ).warning(exc)
        if getattr(turn, "incognito", False):
            return  # 无痕轮绝不发送本事件（§0a——即便假体误产 hits）
        if not pack.hits and not pack.profile_used:
            return  # 无命中且未用 profile：不发（空区块先例），列已写空形态
        await self._publish_and_persist(
            ctx,
            "memory",
            {
                "items": list(pack.hits),
                "profile_used": bool(pack.profile_used),
                "truncated": bool(pack.truncated),
            },
        )
        # MB4 usage 回写（memory-api.md §2 P1 行 + memory-data-model §5/§6）：
        # 命中即触点回写；发布后执行（memory 事件先出，回写耗时不占事件时序）；
        # 失败忽略——增强层降级 REQ-035，不产生 SSE error
        if pack.hits:
            await self._writeback_memory_usage(turn, pack)

    async def _writeback_memory_usage(
        self, turn: Any, pack: "InjectionPack"
    ) -> None:
        """注入命中 usage 回写（memory-api.md §2 时序 P1 行「异步批量回写
        usage_count / last_accessed_at（失败忽略；无痕轮无此步）」；
        memory-data-model §5 短事务变体 + §6「触点回写只更新 last_accessed_at/
        usage_count，不改 confidence」）。

        - 调用方门控：非无痕轮（§0a——上方 incognito return 已挡）且 pack.hits
          非空（无注入即无命中，自然无回写——§2 注）；
        - 批量与失败忽略在 service 层 record_usage_writeback 承载（逐条
          aget→aput，单条失败不中断批次）；本方法外层再兜整体异常（store/工厂
          级失败）→ WARN，主链路永不为记忆让路（REQ-035）；
        - 短事务变体：memory_service_factory 自持 session 写入即提交
          （_default_memory_service_factory 同款 TurnRunner 例外先例）。
        """
        await self._writeback_memory_hits_usage(turn.user_id, pack.hits)

    async def _writeback_memory_hits_usage(
        self, user_id: Any, hits: list[dict[str, Any]]
    ) -> None:
        """usage 触点回写公共实现（常规 hits 与盘点 hits 共用；失败忽略）。"""
        memory_ids: list[str] = []
        for hit in hits:
            hit_id = hit.get("memory_id") if isinstance(hit, Mapping) else None
            if isinstance(hit_id, str) and hit_id and hit_id not in memory_ids:
                memory_ids.append(hit_id)
        if not memory_ids:
            return
        factory = self._memory_service_factory or self._default_memory_service_factory
        try:
            async with factory() as service:
                touched = await service.record_usage_writeback(
                    user_id=str(user_id),
                    memory_ids=memory_ids,
                )
        except Exception as exc:  # noqa: BLE001 —— 增强层降级（REQ-035，不阻塞主链路）
            AgentLog(
                message=(
                    f"记忆 usage 回写失败（降级，不阻塞轮）：{type(exc).__name__}"
                ),
                graph="turn_runner",
            ).warning(exc)
            return
        if touched < len(memory_ids):
            AgentLog(
                message=(
                    f"记忆 usage 回写部分跳过（缺失/单条失败）："
                    f"{len(memory_ids) - touched}/{len(memory_ids)} 条未触点"
                ),
                graph="turn_runner",
            ).info()

    async def _persist_memory_hits(self, turn_id: str, hits: dict[str, Any]) -> None:
        """turns.memory_hits 单列短事务写（注入完成即写一次；_persist_query_type
        同款 TurnRunner 例外先例——行存活防御跳过，零事件面）。"""
        async with self._session_factory() as session:
            row = await session.get(Turn, uuid.UUID(turn_id))
            if row is None:
                return  # 行缺失静默跳过（并发删除防御——_persist_query_type 同款）
            row.memory_hits = hits
            await session.commit()

    async def _maybe_rewrite_inventory_memory_hits(
        self, ctx: "_RunContext", business: Mapping[str, Any]
    ) -> None:
        """盘点轮 turns.memory_hits 列改写（memory-api.md §2/§5.2 v1.13；图外投影期）。

        判据：stage(rewrite, done) ∧ extra.strategy == "recall" ∧ 图前候选成立
        （ctx.memory_inventory 非 None）。命中则以盘点 hits 形态改写列（短事务，
        发布后执行）并做盘点入选条目 usage 触点回写；**不发第二个 memory 事件**
        （事件面零变更，G11）。幂等哨兵防 B19 纠错第二趟重复改写；改写/回写失败
        仅 WARN 不挡主链路（REQ-035）。
        """
        if str(business.get("stage_key")) != "rewrite":
            return
        if str(business.get("status")) != "done":
            return
        inventory = ctx.memory_inventory
        if inventory is None or ctx.memory_inventory_rewritten:
            return
        extra = business.get("extra")
        strategy = extra.get("strategy") if isinstance(extra, Mapping) else None
        if strategy != "recall":
            return
        ctx.memory_inventory_rewritten = True
        hits: dict[str, Any] = {
            "profile_used": bool(inventory.profile_used),
            "items": list(inventory.hits),
        }
        if inventory.truncated:
            hits["truncated"] = True
        try:
            await self._persist_memory_hits(ctx.turn_id, hits)
        except Exception as exc:  # noqa: BLE001 —— 增强层降级（2.5 投影回落常规形态）
            AgentLog(
                message=(
                    "turns.memory_hits 盘点轮改写失败（降级，不阻塞轮）："
                    f"{type(exc).__name__}"
                ),
                graph="turn_runner",
            ).warning(exc)
        if inventory.hits:
            # usage 回写防重口径（主会话裁定）：仅对「盘点入选 ∧ 不在常规 pack
            # hits 交集」补回写——交集条目已由 _emit_memory_hit_event 回写过
            extra_hits = [
                hit
                for hit in inventory.hits
                if str(hit.get("memory_id")) not in ctx.memory_regular_hit_ids
            ]
            if extra_hits:
                await self._writeback_memory_hits_usage(ctx.user_id, extra_hits)

    async def _maybe_persist_regenerate_memory_hits(
        self, ctx: "_RunContext", turn: Any, pack: "InjectionPack"
    ) -> None:
        """regenerate 首写 memory_hits 投影（仅当旧行缺投影时；已有列值不覆盖）。

        regenerate 复用同一 turns 行（§2.12）：原轮已写 memory_hits 的保留旧值
        （不破坏旧轮投影）；仅当列值缺失/空形态时以本轮 pack 首次写入（按
        `search_strategy == "recall"` ∧ 盘点候选选盘点形态，否则常规形态）并触发
        usage 触点回写（首次写入无重复计数）。失败仅 WARN（REQ-035）；**不发 SSE
        memory 事件**（regenerate 事件面零变更）。
        """
        existing = getattr(turn, "memory_hits", None)
        has_existing = (
            isinstance(existing, Mapping)
            and bool(existing)
            and (bool(existing.get("profile_used")) or bool(existing.get("items")))
        )
        if has_existing:
            return
        strategy = str(getattr(ctx, "search_strategy", "") or "")
        if strategy == "recall" and pack.inventory is not None:
            selected = pack.inventory
            hits: dict[str, Any] = {
                "profile_used": bool(selected.profile_used),
                "items": list(selected.hits),
            }
            if selected.truncated:
                hits["truncated"] = True
        else:
            hits = {
                "profile_used": bool(pack.profile_used),
                "items": list(pack.hits),
            }
            if pack.truncated:
                hits["truncated"] = True
        if not hits["items"] and not hits["profile_used"]:
            return
        try:
            await self._persist_memory_hits(ctx.turn_id, hits)
        except Exception as exc:  # noqa: BLE001 —— 增强层降级（2.5 投影缺失回落空形态）
            AgentLog(
                message=(
                    "turns.memory_hits regenerate 首写失败（降级，不阻塞轮）："
                    f"{type(exc).__name__}"
                ),
                graph="turn_runner",
            ).warning(exc)
            return
        if hits["items"]:
            await self._writeback_memory_hits_usage(ctx.user_id, hits["items"])

    async def _consume_memory_directive(
        self, ctx: "_RunContext", turn: Any, directive: Any
    ) -> None:
        """显式「记住…」写入（memory-api.md §3.1）：rewrite/planner 产出后同步调
        save_explicit（毫秒级短事务，不占 SSE 时序——无新事件，反馈走 done 增量）。

        - 门控/去重/PII 全在 service 层（§0a 矩阵第 2 行：无痕轮丢弃=不写不计数，
          INFO+trace metadata；PII 命中=硬拦 done.memory_pii_rejected 可见痕）；
        - 结果累计进 ctx 供 done 增量投影（§5.1：memory_saved 仅 >0 出现；
          memory_pii_rejected 恒 true 仅拦截轮出现）；
        - 失败=增强层降级（REQ-035）：WARN 不产生 SSE error、不影响主链路。
        """
        if not isinstance(directive, Mapping):
            return
        action = directive.get("action")
        if action is not None and action != "save":
            return  # P0 只有 save（forget 留 P1/P2——MDQ-5）；未知 action 静默忽略
        text = directive.get("text")
        if not isinstance(text, str) or not text.strip():
            return  # 空指令=零产出（非错误路径）
        category = directive.get("category")
        category = category if isinstance(category, str) and category.strip() else "fact"
        factory = self._memory_service_factory or self._default_memory_service_factory
        try:
            async with factory() as service:
                outcome = await service.save_explicit(
                    user_id=str(turn.user_id),
                    text=text.strip(),
                    category=category,
                    thread_id=ctx.thread_id,
                    turn_id=ctx.turn_id,
                    incognito=bool(getattr(turn, "incognito", False)),
                )
        except Exception as exc:  # noqa: BLE001 —— 增强层降级（REQ-035）
            AgentLog(
                message=(
                    "显式记忆写入失败（跳过，不影响主链路）："
                    f"{type(exc).__name__}: {str(exc)[:200]}"
                ),
                graph="turn_runner",
            ).warning()
            return
        if outcome.status == "saved":
            ctx.memory_saved += 1
        elif outcome.status == "pii_rejected":
            ctx.memory_pii_rejected = True
            # errors[] 图内诊断（{stage, reason} 零 payload——§3.1；非 API 面，
            # 用户可见痕=done.memory_pii_rejected）。stage=图前首 stage（fast=rewrite/
            # deep=plan/travel=intake——first_stage_key_for_mode 单点，travel 批次 2
            # 残雷收敛：显式写入消费面非 mode 门控，travel 轮 PII 拒写不再误标 rewrite）
            ctx.memory_diagnostics.append(
                {
                    "stage": first_stage_key_for_mode(ctx.mode),
                    "reason": "pii_rejected",
                }
            )

    async def _load_parent_context(self, turn: Any) -> dict[str, Any] | None:
        """父轮上下文装载（REQ-017 消费面，api.md §2.4 v1.28）——短事务只读一次。

        带 `parent_turn_id` 的 fast 轮启动时装配父轮上下文：父轮 `answer_md` 摘要块
        （骨架形态——首段+标题+节首句，即「超 200 字头的摘要块」增量）+ `sources[]`
        URL 表（供 [n] 引用）。返回 `{"query", "block", "sources"}`；不可得（父轮行
        缺失/非终态/空答案/跨线程数据异常）返回 None——零注入零波及，轮照常启动。

        - 装载体资格同 §2.4 挂载口径（completed/degraded，`_PARENT_CONTEXT_STATUSES`）；
        - 父轮块并入 history 行集（调用方）→ `_sanitize_history_rows` 同一脱敏管道
          （契约「父轮块经 history 既有脱敏管道」，与线程历史行同源）；
        - `sources` 卡片为 sources 事件批同形 dict（url/title/snippet/source_type/
          score）——synthesis 引用映射供给面与补行持久化
          （`_persist_parent_source_appends`）共用同形状，零二次映射。

        **去引用锚点形态（ARCH §6.5 v1.70）**：块内不呈现父轮 ref_no 编号——摘要在
        `extract_answer_skeleton` 后剔除 `[n]`/`［n］` 锚点（`_strip_citation_anchors`），
        URL 表以「- 标题：URL」无编号形态列出，并在表头附引用指引（父轮来源已并入本轮
        来源列表、引用一律用本轮 [n]）。轮内接续编号取决于本轮 web_search 后的 fused
        数量，装配期不可预知——编号映射由 synthesis 供给面承担，父轮块只供内容。
        """
        parent_id = getattr(turn, "parent_turn_id", None)
        if not parent_id:
            return None
        async with self._session_factory() as session:
            parent = await session.get(Turn, uuid.UUID(str(parent_id)))
            if (
                parent is None
                or str(parent.thread_id) != str(turn.thread_id)
                or str(parent.status) not in _PARENT_CONTEXT_STATUSES
                or not str(parent.answer_md or "").strip()
            ):
                return None
            rows = (await session.execute(parent_sources_statement(str(parent.id)))).all()
        summary = _strip_citation_anchors(
            extract_answer_skeleton(
                str(parent.answer_md), max_chars=PARENT_CONTEXT_SUMMARY_CHARS
            )
        ).strip()
        # URL 表无编号（去引用锚点形态）：仅 URL 供核对，取号面=本轮来源列表。
        # **标题与 URL 双单元格**均为外部一手内容（Source 行源自搜索结果）→ 表行按
        # `_clean_table_cell` 中性化：控制符/换行折叠（防破表 + 防多行文本抬升为
        # 提示词正文）、包裹标记实体化、引用锚点剔除（评审 P2-2 + 追加工单——URL
        # 单元格同注入面，history 面 Q:/A: 裸拼无包裹无转义）。仅 display copy：
        # 返回的 `sources` dict 与 DB 原值不动（匹配/落库零影响）。
        table = [
            f"- {_clean_table_cell(str(title))}：{_clean_table_cell(str(url))}"
            for _ref_no, title, url, _snippet, _source_type, _score in rows
            if url
        ]
        sections: list[str] = []
        if summary:
            sections.append(f"（上一轮深度报告摘要，供追问参考）\n{summary}")
        if table:
            sections.append(PARENT_SOURCE_GUIDANCE + "\n" + "\n".join(table))
        if not sections:
            return None
        return {
            "query": str(parent.query),
            "block": "\n\n".join(sections),
            "sources": [
                {
                    "url": url if url is not None else None,
                    "title": str(title or ""),
                    "snippet": str(snippet or ""),
                    "source_type": str(source_type or "web"),
                    "score": float(score) if score is not None else None,
                }
                for _ref_no, title, url, snippet, source_type, score in rows
            ],
        }

    @staticmethod
    def _sanitize_history_rows(
        rows: list[Any], safety: SafetyConfig | None
    ) -> list[Any]:
        """历史载体装配前统一脱敏（history 出域缺口）：批次 2a 后消费面=REQ-017 父轮
        块与 ADR-M3 入口/沉淀消息（messages 即新的历史载体）。

        缺口根因（Langfuse trace 6cdec1eb 实证）：sanitize 通道此前只覆盖当前轮 query
        （safety_check Stage A）；追问轮 history 块读的是前轮 `turns.query` 原文，前轮
        PII 经 history 注入 rewrite/planner 提示词出域到 LLM 提供商。本方法对
        `(query, answer_md)` 两个元素分别跑 `detect_pii` + `sanitize`（纯函数，占位词
        与当前轮同口径）——答案元素一并处理：沉淀头/父轮块同样进提示词，不得携带
        前轮 PII。

        `safety is None` 原样返回（fail-open / kill switch）：spec 缺 safety 节或
        `safety.enabled=false` → `load_safety_config` 返 None，契约语义「单键热更即
        全链直通」——此处**不得**做成无条件脱敏，否则回退门失效。落库原文不受影响
        （§2.5 turns.query 事实源口径不变，只改进程内装配出的提示词侧副本）。
        """
        if safety is None:
            return rows
        return [
            (
                sanitize(str(query), detect_pii(str(query))),
                sanitize(str(answer_md or ""), detect_pii(str(answer_md or ""))),
            )
            for query, answer_md in rows
        ]

    async def _can_start(self, row: Any) -> bool:
        """启动条件（每线程同时一轮）：无其他 ACTIVE 轮 + 抢占/FIFO 次序约束。

        - 常规：queued FIFO（更早提交者先行）；
        - 抢占（裁决 A，2026-11-08）：线程存在未终态抢占轮（interrupt/rollback
          新轮）时——抢占轮 bypass FIFO 直接启动，既有 queued 轮顺延等待
          （「打断后立即执行新轮、不经排队；已有 queued 不受影响保持排队」）；
          抢占轮终态后标记清除（_persist_terminal），恢复常规 FIFO；
        - 陈旧标记自愈（评审 P2）：登记发生在请求事务内（resolve），事务回滚时
          新轮行消失、唯终态清除点永不到达。消费时校验被引用轮仍在场且未终态，
          失配即清标记并按常规 FIFO 放行——否则本线程 queued 轮被永久阻塞
          （0.2s 兜底轮询空转至进程重启）。已知取舍：登记先于 commit，被引用轮
          在提交前对该查询不可见 → 理论上存在毫秒级窗口使本方法提前自愈（抢占
          次序退化为常规 FIFO，仍会执行、无阻塞无数据损失）；换取的是任何回滚
          路径都不会留下永久标记（无时间阈值/常量，判据全来自 DB 事实源）。
        """
        thread_id = str(row.thread_id)
        preemptor = self._preempt_turns.get(thread_id)
        stmt = select(Turn).where(
            Turn.thread_id == row.thread_id,
            Turn.id != row.id,
            # B22 awaiting 占线（api.md §2.5 语义①）——queued 轮等待 awaiting 收口
            Turn.status.in_([*ACTIVE_STATUSES, QUEUED_STATUS, AWAITING_APPROVAL_STATUS]),
        )
        async with self._session_factory() as session:
            rows = (await session.scalars(stmt)).all()
        if preemptor is not None and preemptor != str(row.id):
            if not self._preemptor_alive(preemptor, rows):
                self._forget_preempt(thread_id, preemptor)
                preemptor = None
        for other in rows:
            if other.status in ACTIVE_STATUSES:
                return False
            if other.status == QUEUED_STATUS and other.created_at < row.created_at:
                if preemptor != str(row.id):
                    return False  # queued FIFO：更早提交者先行（抢占轮 bypass）
        if preemptor is not None and preemptor != str(row.id):
            return False  # 未终态抢占轮在场：既有 queued 顺延（裁决 A）
        return True

    async def _promote_running(self, turn_id: str) -> bool:
        """pending/queued → running（短事务；started_at=图运行开始——排队时长可观测）。

        条件推进（评审 P1）：仅 pending/queued 可推 running——queued 取消与
        promote 交错时行已终态（canceled），本方落败返回 False、调用方不执行，
        杜绝「canceled 被改回 running 再覆写 completed」的双终态。
        """
        async with self._session_factory() as session:
            row = await session.get(Turn, uuid.UUID(turn_id), with_for_update=True)
            if row is None or row.status not in ("pending", QUEUED_STATUS):
                return False
            row.status = "running"
            row.started_at = datetime.now(UTC)
            await session.commit()
            return True

    async def _wait_thread_change(self, thread_id: str) -> None:
        """等待线程变更信号（0.2s 兜底轮询——DB 是事实源，event 仅延迟优化）。"""
        event = self._thread_events.setdefault(thread_id, asyncio.Event())
        try:
            await asyncio.wait_for(event.wait(), timeout=0.2)
        except TimeoutError:
            pass
        event.clear()

    def _nudge_thread(self, thread_id: str) -> None:
        event = self._thread_events.get(thread_id)
        if event is not None:
            event.set()
        # M6 批次 6（trigger A）：线程活动信号 → 抽取 idle 计时器重置（best-effort
        # ——钩子异常不影响调度；缺事件循环时 note_activity 自守卫跳过）
        if self._activity_hook is not None:
            try:
                self._activity_hook(thread_id)
            except Exception as exc:  # noqa: BLE001 —— 增强层降级
                AgentLog(
                    message=f"抽取 idle 活动钩子异常（跳过）：{type(exc).__name__}",
                    graph="turn_runner",
                ).warning()

    @staticmethod
    def _fail_ctx(ctx: "_RunContext | None", turn: Any) -> "_RunContext":
        """组装段异常收尾 ctx（评审 P2）：快照捕获阶段失败时 ctx 尚未建成——
        回落最小 ctx（零内容），_fail_turn 零内容 failed 分支语义不变。"""
        if ctx is not None:
            return ctx
        return _RunContext(
            turn_id=str(turn.id), thread_id=str(turn.thread_id), user_id=turn.user_id
        )

    # ---- TurnRunner：图执行 + 事件翻译（ARCH §6.1）----

    async def _execute_turn(self, turn: Any, *, resume: dict[str, Any] | None = None) -> None:
        """执行单轮：astream 三流消费 → 翻译 → publish/落库 → 终态收尾。

        - OQ-11：运行开始一次性捕获 spec/mapping 快照存入 _RunContext——轮内全部
          读取（timeout/注入 state 的 spec/chat 模型解析）一律走该快照，热更不串轮；
        - 初始 state 注入 FastState 全量输入（ARCH §4.1）：历史装配（DB 短事务）+
          query_lang 前置纯代码判定（OQ-2）+ chat_model_key 复用 resolve_chat_model；
          images 恒空（M4 视觉轮预留）；
        - 取消感知在每个事件边界（含启动前）——pop 标志即收尾 canceled；
          timeout 守卫 = asyncio.timeout(spec.<mode>.turn_timeout_s) 包整个 astream；
        - 组装段（快照捕获→首个 stage 发布）同在异常收口面（评审 P2）：任一异常
          复用 _fail_turn（该段恒零内容 → failed + error + close_channel，无 done），
          异常不外泄、turn 不永卡 running、队头必被 nudge；
        - **B22 两阶段恢复**（plan §3.4/ADR-019，resume 面归 resume_turn 调用）：
          resume 非空=阶段 2——query_lang 读 turns 列（阶段 1 已持久化，不重判定）、
          初始 state 叠加门载荷（rewritten_queries/query_type/time_range）+
          approval_choice；kb_only 注入门内 TopK 并集进 candidates（约束④，入口
          路由直达 merge_dedupe 零 kb Send）；ctx.awaiting_ms 注入（终态 duration
          扣除等待段）；首 stage=KB-only 由恢复入口发 stage(search,running,
          label=检索知识库)（api.md §7.2:845——web 形态沿 web_search index-0 单对
          不重复发）；**阶段 2 独立完整包络**（asyncio.timeout 与 TurnDeadline 均
          重建——awaiting 不占协程不占轮预算）。
        """
        turn_id = str(turn.id)
        thread_id = str(turn.thread_id)
        # 组装段（快照捕获→首个 stage 发布）异常收口（评审 P2）：此前该段位于 try 之外，
            # 任一异常（父轮块/messages 装配 DB 故障 / bind·resolve 装载失败 / resolve_chat_model
        # 键漂移 / first_stage 发布失败）外泄为未处理栈 → turn 永卡 running（无终态
        # 落库、无 SSE 终态、队头不被 nudge）。整段纳入 try 后复用既有 failed 收尾
        # 路径 _fail_turn（与 astream 段异常处理同语义：SearchChainUnavailable→500201、
        # 其余→500001，不发明新事件类型）；该段恒零内容（sources 未发布）→ error 后
        # 直接关闭、无 done（api.md §7.1 v1.10 例外条），failed 终态经 §2.5 对账。
        ctx: _RunContext | None = None
        try:
            ctx = _RunContext(
                turn_id=turn_id,
                thread_id=thread_id,
                user_id=turn.user_id,
                mode=str(turn.mode),  # 图外钩子触发条件（deep 永不触发）
                query=str(turn.query),
                spec_payload=self._capture_spec_payload(),
                mapping_payload=self._capture_mapping_payload(),
                mcp_payload=self._capture_mcp_payload(),
            )
            # 轮级 usage collector（M2 批次 1 方案 A，fast/deep 通用）：随 callbacks
            # 并列注入（下方 config），ctx 持引用供 _finish_completed 消费
            ctx.usage_collector = UsageCollector()
            # awaiting_ms 前置（评审 medium#2/F2）：启动前取消收尾（下方入口 pop）
            # 的 canceled 轮同样扣除等待段——须先于 pop 可用
            ctx.awaiting_ms = int((resume or {}).get("awaiting_ms") or 0)
            timeout_s = self._turn_timeout_s(ctx.spec_payload, str(turn.mode))
            cancel_reason = self._cancel_flags.pop(turn_id, None)
            if cancel_reason is not None:  # 启动前已被取消/打断：零业务事件直接收尾
                await self._finish_canceled(
                    turn_id,
                    thread_id,
                    reason=cancel_reason,
                    duration_offset_ms=ctx.awaiting_ms,
                )
                self._nudge_thread(thread_id)
                return
            if resume is not None:
                ctx.resumed = True
                # 跨阶段 usage 回灌（评审 medium#3，plan §3.3）：阶段 1 收口预写
                # turns.usage 快照 → 阶段 2 collector 注入，done.usage/§2.5 usage
                # 承载两阶段合计（快照预写形态见 _finish_awaiting）
                usage_prior = resume.get("usage_prior")
                if isinstance(usage_prior, Mapping) and usage_prior:
                    ctx.usage_collector.restore_totals(dict(usage_prior))
                # 阶段 2：query_lang 阶段 1 已判定并持久化（turns 列）——直读不重判定
                query_lang = str(turn.query_lang) if turn.query_lang else detect_query_lang(str(turn.query))
                ctx.query_lang = query_lang
                # M4 批次 3（F3）：恢复轮 vision 观测载体重建（resume 入口自
                # turns.timing.vision / turn_images 行重建注入）——阶段 2 跳过
                # planner 不发 stage(plan,done)，extra.vision 载体结构性缺席，载体
                # 并入恢复后首个 done 帧面（timing.vision 同值重写；诊断面空集=no-op）。
                # 键缺省 None=旧载荷形态回落（G3）。
                rebuilt_vision = resume.get("vision_extra")
                if isinstance(rebuilt_vision, Mapping) and rebuilt_vision:
                    ctx.vision_extra = {
                        "image_count": int(rebuilt_vision.get("image_count") or 0),
                        "note_chars": int(rebuilt_vision.get("note_chars") or 0),
                        "ms": int(rebuilt_vision.get("ms") or 0),
                    }
                    ctx.vision_timing = dict(ctx.vision_extra)
            else:
                query_lang = detect_query_lang(str(turn.query))
                ctx.query_lang = query_lang  # 图外钩子提示词的语言跟随源（与图内注入同值）
                await self._persist_query_lang(turn_id, query_lang)
                # HITL 手动重选捕获消费（api.md §2.1 v1.46）：一次性 pop（仅非 resume
                # ——override 轮无审批行无阶段 2，resume 路径结构性无捕获可消费）；
                # 暂存 ctx 供 initial_state 注入与 _merge_override_hitl_extra 补写。
                ctx.hitl_override = self._hitl_overrides.pop(turn_id, None)
            # 搜索链轮启动冻结（nacos-config §2：装载决策读熔断实时态一次，轮内中途熔断不切换）
            tools_registry = (
                self._tools_registry
                if self._tools_registry is not None
                else get_tools_registry()
            )
            tools_registry.bind(ctx.mcp_payload)  # 连接条目+熔断参数按本轮快照刷新（指纹缓存复用）
            search_chain = tools_registry.resolve(ctx.mcp_payload, query_lang)
            read_chain = tools_registry.resolve_read(ctx.mcp_payload)  # M2 批次 2：读取链轮启动
            #   冻结（deep research 注入面——nacos §2 v1.8 主备条件装载，与搜索链同语义）
            if search_chain.degraded or not search_chain.sources:
                servers = ctx.mcp_payload.get("servers") if isinstance(ctx.mcp_payload, Mapping) else None
                server_summary = (
                    {name: entry.get("enabled") for name, entry in servers.items()}
                    if isinstance(servers, Mapping)
                    else f"payload-type={type(ctx.mcp_payload).__name__} keys={list(ctx.mcp_payload)[:5] if isinstance(ctx.mcp_payload, Mapping) else 'N/A'}"
                )
                creds = {name: tools_registry.credential_ready(name) for name in ("tavily", "bocha", "searxng", "anysearch")}
                AgentLog(
                    message=f"搜索链降级/不可用：{search_chain.detail}（sources={search_chain.sources}，servers-enabled={server_summary}，creds={creds}）",
                    graph="turn_runner",
                ).warning()
            chat_model_key, _ = resolve_chat_model(
                str(turn.chat_model_key), ctx.mapping_payload
            )
            # 短期记忆（ADR-M3，批次 2a）：**TurnRunner history 注入下线**（MQ-2 硬约束
            # ——不得并存两套短期记忆机制）。线程历史由 checkpointer messages 通道供给，
            # rewrite/planner/synthesis 在图内经 short_memory 窗口消费；TurnRunner 侧
            # 只做：①本轮 HumanMessage 注入（fresh 轮；resume 轮阶段 1 已注入不重复）；
            # ②逐轮通道重置（initial_state 覆写全部 per-turn 键——见下方 _TURN_RESET）；
            # ③REQ-017 父轮块独立键装配（非 history 通道——契约依据见 MainState.parent_block 注）。
            safety_cfg = load_safety_config(ctx.spec_payload)
            parent_ctx = await self._load_parent_context(turn)
            parent_block = ""
            if parent_ctx is not None:
                # 父轮块与线程历史同过统一脱敏管道（_sanitize_history_rows 单行复用
                # ——history 出域缺口修复同款，safety 关（kill switch）原样直通）
                ((parent_query_s, parent_block),) = self._sanitize_history_rows(
                    [(str(parent_ctx["query"]), str(parent_ctx["block"]))], safety_cfg
                )
            # M4 批次 3 前置步骤①（恒查一次，K——唯一前缀索引在位；无行即零 vision
            # 路径=G3）：历史装配区同段短事务（_load_parent_context 同款，排在其后——
            # 既有按序出列假体的出列序零扰动）；F4 守卫判据=`turn.vision_note` 已
            # 落库即跳过（弃用 resume is None 判据）——resume/regenerate/队列晋升
            # 重入一律读回不重转写。
            image_rows = await self._load_turn_image_rows(turn_id)
            vision_pending = bool(image_rows) and not (
                getattr(turn, "vision_note", None) or ""
            )
            fast_mode = is_fast_mode(turn.mode)
            # 逐轮通道重置（批次 2a ADR-M3——checkpointer 挂根图后 MainState 全通道
            # 跨轮持久）：LastValue 通道由本 dict 显式覆写回每轮初值，等价于旧
            # 「每轮 fresh channels」语义（漏重置的键会把前轮终值带入后轮——START
            # 路由/纠错轮帽/门载荷判据均会被陈旧值污染）。messages/summary 不在重置
            # 面：messages=跨轮记忆本体（本轮 HumanMessage 见下），summary=跨轮
            # running summary（summarize 节点产出，零重置）。
            initial_state: dict[str, Any] = {
                "turn_id": turn_id,
                "thread_id": thread_id,
                "user_id": str(turn.user_id),
                "mode": str(turn.mode),
                "query": str(turn.query),
                "chat_model_key": chat_model_key,
                "query_lang": query_lang,
                "spec": dict(ctx.spec_payload),  # MappingProxyType → 可序列化 dict 随 state 进图
                "images": [],  # M4 批次 3：附图走 vision_note 文字通道，本键恒空
                # ---- per-turn 通道重置（MainState 每键显式回初值）----
                "parent_turn_id": "",
                "parent_sources": [],
                "parent_block": "",
                "vision_note": "",  # 覆盖 F4 读回通道（下方 stored_vision_note 在场覆写）——
                #                     前轮附图转写块不得泄漏进本轮无图轮提示词
                "approval_choice": "",
                "approval_note": "",
                "kb_gate_action": "",
                # 判定面键用 None 重置（非 ""——_merge_gate_hitl_extra 以 `is None`
                # 判非门轮；子图通道 diff 会把输入种子值带进 final_state，存在即触达）
                "kb_gate_verdict": None,
                "kb_gate_subqueries": [],
                "kb_gate_previews": [],
                "kb_gate_payload": None,
                "kb_gate_audit": None,
                "kb_gate_ms": 0,
                "hitl_scope_override": "",
                "hitl_reselect_of": "",
                "time_range": None,
                "rewritten_queries": [],
                "query_type": "",
                "answerable_from_knowledge": False,
                "search_strategy": "",
                "kb_route": "",
                "correction_round": 0,
                "candidates": [],
                "images_raw": [],
                "fused": [],
                "subtopics": [],
                "outline": [],
                "needs_code_exec": False,
                "code_exec_summary": "",
                "code_exec_artifacts": [],
                "subagent_reports": [],
                "visited_urls": [],
                "searched_queries": [],
                "snapshots": [],
                "collected_sources": [],
                "reflect_round": 0,
                "gaps": [],
                "report_md": "",
                "usage_total": 0,
                # travel 产出四键逐轮重置（TravelState 跨轮持久面——防前轮 travel
                # 产物泄漏后轮；关闸期 travel 轮不存在=零行为变化 G3）
                "travel_brief": {},
                "travel_domain_cards": [],
                "travel_conflicts": [],
                "travel_fixed": 0,
                # travel 批次 4 扩三键逐轮重置（钉定书 §四/§五/§八——回路计数/TripPlan
                # 载体/登记行旁路源；关闸期 travel 轮不存在=零行为变化 G3）
                "travel_plan": {},
                "travel_conflict_round": 0,
                "travel_artifacts": [],
                # travel 批次 5 双门键逐轮重置（图内 state-only 零落库列——输出键
                # 防前轮挂起信号泄漏后轮；输入键 intake_resume/selection 由恢复
                # 路径显式注入，键可省=常规轮零键 G3）
                # 根因防泄漏（P0）：intake_resume 曾漏重置——根图 checkpointer 跨
                # `_execute_turn` 调用持久 MainState 通道，intake 复检 resume 注入的
                # intake_resume 会残留到 trip_approval approve 后的阶段 2 首跑；
                # route_by_travel_resume 优先命中 intake_resume 分支 → 重入
                # intake→orchestrate→conflict → 二次挂门撞 uq_turn_approvals_turn。
                # 每轮初态显式清空，仅恢复路径按需显式注入。
                "intake_resume": {},
                "intake_action": "",
                "intake_requested": {},
                "intake_wrapup": False,
                "trip_gate_payload": None,
                "trip_gate_verdict": "",
                "selection": "",
                "degraded": False,
                "degraded_reason": None,
                "errors": [],
                # safety 标注（脱敏轮 safety_check 产出）——同 per-turn 面
                "safety_category": "none",
                "safety_action": "sanitize",
            }
            # ADR-M3 本轮入口消息（仅 fresh 轮；resume 轮阶段 1 已注入不重复——
            # add_messages 无幂等去重，重复注入=窗口重复条目）。注入值过 PII 脱敏
            # （与历史行集同一管道/判据——messages 即新的历史载体，前轮 PII 出域
            # 缺口修复语义在沉淀入口延续；safety 关（kill switch）原样直通）。
            if resume is None:
                query_text = str(turn.query)
                if safety_cfg is not None:
                    query_text = sanitize(query_text, detect_pii(query_text))
                initial_state["messages"] = [HumanMessage(content=query_text)]
            # M4 批次 3 前置步骤②（F4 读回通道）：turns.vision_note 已落库（成品块）
            # → 直注入零二次处理（过滤/转义/包裹均不重跑）
            stored_vision_note = getattr(turn, "vision_note", None)
            if stored_vision_note:
                initial_state["vision_note"] = str(stored_vision_note)
            # REQ-017 父轮块注入（仅 parented fast 轮）：parent_block=父轮摘要块+URL 表
            # （已脱敏）；parent_turn_id=synthesis {{history_block}} 渲染条件判定键；
            # parent_sources=引用映射供给面（[N+1..] 编号稳定语义零回归——v1.70 供给面注）。
            if fast_mode and parent_ctx is not None:
                initial_state["parent_turn_id"] = str(turn.parent_turn_id)
                initial_state["parent_block"] = parent_block
                if parent_ctx["sources"]:
                    initial_state["parent_sources"] = parent_ctx["sources"]
            # decision 分歧采集的 history 快照（§1.21 / 方案 §3.1）：与图内 decision
            # `build_state_text` 输入同形（{q, a_head} 窗口条目——ADR-M3 后图内窗口
            # 源=checkpointer messages 通道）。常规轮零 checkpoint 读（采集面
            # shadow_collect 缺省关）；采样开启轮经 _load_prior_messages 读回持久通道
            # 窗口（增强层——读回失败/无 checkpoint 回落空窗口，不影响主链路）。
            if fast_mode and resolve_shadow_collect():
                ctx.history = history_window_from_messages(
                    await self._load_prior_messages(thread_id),
                    window_turns_from_spec(ctx.spec_payload),
                )
            # HITL 手动重选注入（api.md §2.1 v1.46）：捕获在场才落键（**为空时键
            # 不存在**——G3 逐字节：initial_state 形状与现状完全一致）；scope 进图
            # 驱动门跳过与范围直跑，reselect_of 仅作留痕帧回带源（审计传输键）。
            # resume 轮结构性无捕获（override 轮无阶段 2），不注入。
            if resume is None and ctx.hitl_override:
                initial_state["hitl_scope_override"] = str(ctx.hitl_override.get("scope") or "")
                reselect_of = ctx.hitl_override.get("reselect_of")
                if reselect_of:
                    initial_state["hitl_reselect_of"] = str(reselect_of)
            if resume is not None:
                # 阶段 2 叠加（plan §3.4——持久化载荷重建，不重改写）。mode 分叉
                # （B22 批次 4）：fast=rewritten_queries 自载荷 + kb_only 门内 TopK
                # 并集注 candidates（约束④）；deep=planner 产物恢复（subtopics/
                # outline 自 gate_payload.planner——阶段 2 跳过 planner，ARCH §4.2
                # 分期注；deep 无 candidates 消费通道零注）。approval_choice 驱动
                # 两图 START 条件入口；query_type/time_range 两模式同源载荷恢复
                # （deep 侧供 research 子代理 time_range 透传）。
                gate_payload = resume.get("gate_payload") or {}
                if is_travel_mode(turn.mode):
                    # 批次 5 travel 恢复注入（双门实装——批次 2 雷区⑥ `!= "deep"`
                    # 形态钉分支保留）：
                    trip_rebuild = resume.get("trip_rebuild")
                    if isinstance(trip_rebuild, Mapping) and trip_rebuild:
                        # trip_approval 重建链（approve/adjust 直达 writer——图
                        # START 条件入口分派）：域卡 list/plan/冲突/brief 注入
                        initial_state["approval_choice"] = str(
                            resume.get("approval_choice") or ""
                        )
                        initial_state["travel_domain_cards"] = list(
                            trip_rebuild.get("cards") or []
                        )
                        initial_state["travel_brief"] = dict(
                            trip_rebuild.get("brief") or {}
                        )
                        initial_state["travel_plan"] = dict(
                            trip_rebuild.get("plan") or {}
                        )
                        initial_state["travel_conflicts"] = list(
                            trip_rebuild.get("conflicts") or []
                        )
                        selection = str(resume.get("selection") or "")
                        if selection:
                            initial_state["selection"] = selection
                        if resume.get("note"):
                            initial_state["approval_note"] = str(resume["note"])
                    intake_resume = resume.get("intake_resume")
                    if isinstance(intake_resume, Mapping) and intake_resume:
                        # intake 复检（过门/再挂/超时兜底收尾三臂——节点复检；
                        # submit 复检与扫描 timeout_assist 两源共用）
                        initial_state["intake_resume"] = dict(intake_resume)
                        initial_state["travel_brief"] = dict(
                            intake_resume.get("brief") or {}
                        )
                elif fast_mode:
                    initial_state["rewritten_queries"] = list(gate_payload.get("rewritten_queries") or [])
                    initial_state["query_type"] = str(gate_payload.get("query_type") or "other")
                    initial_state["time_range"] = gate_payload.get("time_range")
                    initial_state["approval_choice"] = str(resume.get("approval_choice") or "both")
                    # 评审 F1/F4（api.md §2.13「note 进 synthesis 用户角色」）：R35 sanitize
                    # 后的 note 注入图 state（synthesis 消费；空 note 零键=非门轮逐字节）
                    if resume.get("note"):
                        initial_state["approval_note"] = str(resume["note"])
                    if resume.get("approval_choice") == "kb_only":
                        initial_state["candidates"] = list(gate_payload.get("kb_candidates") or [])
                else:
                    planner_payload = gate_payload.get("planner")
                    planner_payload = planner_payload if isinstance(planner_payload, Mapping) else {}
                    initial_state["subtopics"] = list(planner_payload.get("subtopics") or [])
                    initial_state["outline"] = list(planner_payload.get("outline") or [])
                    # M4 批次 1 段 2：needs_code_exec 恢复面（gate_payload.planner
                    # 持久化随批——HITL 门轮阶段 2 恢复不丢计算信号；缺键=旧载荷形态
                    # 回落 False=双开关门关，现状逐字节）
                    initial_state["needs_code_exec"] = bool(planner_payload.get("needs_code_exec"))
                    initial_state["query_type"] = str(gate_payload.get("query_type") or "other")
                    initial_state["time_range"] = gate_payload.get("time_range")
                    initial_state["approval_choice"] = str(resume.get("approval_choice") or "both")
                    # note 注入面两模式同构（deep 消费点——writer/orchestrator 用户角色，
                    # 随批次 4 契约增量钉正；注入本身模式无关）
                    if resume.get("note"):
                        initial_state["approval_note"] = str(resume["note"])
            if resume is not None and resume.get("travel_replan") and is_travel_mode(turn.mode):
                # travel regenerate 全量重规划（钉定书 §四.5——§7.4:1454
                # stage(intake,running) 起；同轮非新轮）：行内 overrides×brief 合并
                # 成新 brief（overrides 通道 A 快照=提交值原样留痕的单一事实源）→
                # intake_resume 注入（复检臂：仍缺硬必答→再挂 intake 门——api.md
                # :444「brief 合并后仍缺硬必答→复检再挂」；registry_fields 缺省=
                # 复检回落当次 spec 注册表——regenerate 用当次新快照语义）。
                # D1 组合判据：种子在场（regenerate 提交时 failed∧域卡在档）→ 注入
                # 域卡只重派缺失域；completed/degraded → 不注入四域全量重跑。
                async with self._session_factory() as session:
                    intake_row = (
                        await session.scalars(
                            select(TurnIntake).where(TurnIntake.turn_id == uuid.UUID(turn_id))
                        )
                    ).first()
                base_brief = dict(intake_row.brief or {}) if intake_row is not None else {}
                overrides = (
                    dict(intake_row.overrides)
                    if intake_row is not None and isinstance(intake_row.overrides, Mapping)
                    else {}
                )
                fields = dict(base_brief.get("fields") or {})
                for key, value in overrides.items():
                    fields[str(key)] = {"value": value, "source": "user"}
                base_brief["fields"] = fields
                if turn_id in self._travel_replan_failed_seeds:
                    cards = domain_cards_map_to_list(
                        getattr(turn, "travel_domain_cards", None)
                    )
                    if cards:
                        initial_state["travel_domain_cards"] = cards
                initial_state["travel_brief"] = base_brief
                initial_state["intake_resume"] = {
                    "brief": base_brief,
                    "source": "regenerate",
                }
            # M5 批次 2b→M6 批次 6：记忆注入钩子（memory-api.md §2「TurnRunner 图
            # 启动前」；M6 批次 6 起**提前至首 stage 发布前**——§5.2 memory 事件
            # 「注入完成后、首个 stage 事件之前」时序钉定；注入检索 P50≈170ms 在
            # ARCH §4.3「首个 stage ≤1s」预算内；门控/降级语义见方法注；resume 轮
            # 同样执行——阶段 2 synthesis 仍消费 memory_block 通道）
            memory_pack = await self._apply_memory_injection(ctx, turn, initial_state)
            # M6 批次 6（REQ-040，§5.2）：SSE memory 事件 + turns.memory_hits 落库
            # （注入完成即写一次；无痕轮绝不发送、零命中且未用 profile 不发——见方法注）
            await self._emit_memory_hit_event(ctx, turn, memory_pack)
            # 首 stage 图前同步发布（ARCH §4.3「首个 stage ≤1s」的结构性保证：不等 LLM/
            # 图首帧——rewrite/plan 节点内不再发 running，避免重复 seq）。M2 批次 1：
            # 首 stage 按 mode——deep=plan（api.md §7.4 深度序列首事件 + §7.4 v1.4 注
            # 「首个 stage 事件即执行开始（fast=rewrite、deep=plan）」），fast 维持 rewrite。
            first_stage_key = first_stage_key_for_mode(turn.mode)
            if resume is not None:
                # 阶段 2 首 stage（api.md §7.2:845 归属注）：kb_only 无 web Send——
                # stage(search,running,label=检索知识库) 由恢复入口发布（不重复发
                # running）；web 形态（仅网络/两者都要）沿 web_search index-0 单对
                # 帧形态不变、恢复入口零发射。B22 批次 4：**fast 专属**——deep 阶段 2
                # research 入口自发 stage(search,running,extra.subagents)（§7.4 深度
                # 主干），恢复入口不重复发（api.md §7.4:1723 deep 同构注）
                if fast_mode and resume.get("approval_choice") == "kb_only":
                    first_stage = {
                        "stage_key": "search",
                        "status": "running",
                        "label": "检索知识库",
                    }
                    await self._publish_and_persist(ctx, "stage", first_stage)
                    self._absorb_stage(ctx, first_stage)
            else:
                first_stage: dict[str, Any] = {
                    "stage_key": first_stage_key,
                    "status": "running",
                }
                await self._publish_and_persist(ctx, "stage", first_stage)
                self._absorb_stage(ctx, first_stage)  # timing.stages 配对开档（done 帧到达时合档）
            # M4 批次 3 前置步骤④（F2 钉死位置：首 stage 发布后、astream 前——首
            # stage 图前同步发布的结构性保证〔ARCH §4.3「首个 stage ≤1s」〕不被转写
            # 阻塞；**规格明写：附图轮首 stage→rewrite done（deep=plan done）间隔含
            # vision 转写时长——观测注记非缺陷、不另设上限**）。转写面服务内全吸收；
            # False=取消竞态已收尾（F6），调用方直接 return（note 不落库、不进图）。
            if vision_pending:
                if not await self._run_vision_prestep(ctx, turn, initial_state, query_lang):
                    return
        except SearchChainUnavailable as exc:
            # 装载失败（连接指针缺失等）：与 astream 段同码（§7.2 全部搜索源不可用）
            await self._fail_turn(
                self._fail_ctx(ctx, turn),
                code="500201",
                message="全部搜索源不可用，请稍后重试",
                exc=exc,
            )
            return
        except Exception as exc:
            await self._fail_turn(
                self._fail_ctx(ctx, turn), code="500001", message="内部错误", exc=exc
            )
            return
        final_state: dict[str, Any] = {}

        def _terminal_query_type() -> str | None:
            """终态落库题型（v1.24；终验 P1 修复）：final_state 优先（首跑 rewrite/
            planner 产出），恢复轮回落持久化载荷 `gate_payload.query_type`——阶段 2
            跳过 rewrite/planner，final_state 结构性无该键（initial_state 注入值不
            进 updates 合并面）。非法/缺失一律 None（_query_type_or_none 同口径）。
            """
            value = final_state.get("query_type")
            if value is None and resume is not None:
                payload = resume.get("gate_payload")
                if isinstance(payload, Mapping):
                    value = payload.get("query_type")
            return _query_type_or_none(value)

        try:
            # ADR-M3：checkpointer 借出（懒加载单例；REQ-035 增强层降级——装配失败
            # WARN 后本轮无跨轮记忆继续，不阻塞主链路；正常轮下一轮恢复）。
            checkpointer = None
            if self._checkpointer_provider is not None:
                try:
                    checkpointer = await self._checkpointer_provider()
                except Exception as exc:  # noqa: BLE001 —— 增强层降级（不置 degraded）
                    AgentLog(
                        message=(
                            "checkpointer 装配失败（本轮无跨轮短期记忆，主链路继续）："
                            f"{type(exc).__name__}: {str(exc)[:200]}"
                        ),
                        graph="turn_runner",
                    ).warning()
                    checkpointer = None
            async with asyncio.timeout(timeout_s) as tm:
                # M7 批次 2（OQ-61）：句柄入 ctx——翻译面消费 stage(file_gen, running)
                # 帧时 reschedule 轮包络（正文包络+turn_extra_timeout_s，绝对时刻）
                ctx.timeout_handle = tm
                graph_stream = self._graph.astream(
                    initial_state,
                    config={
                        "configurable": {
                            "thread_id": thread_id,
                            "turn_id": turn_id,
                            # ADR-M3（批次 0 钉版）：configurable 必含 checkpoint_ns=""
                            #（库实现必读该键，缺失→KeyError）；checkpointer 经
                            # configurable 借出（CONFIG_KEY_CHECKPOINTER 借出通道
                            # 常量——根图 loop 在
                            # ns="" 持久 MainState 通道、子图 loop 经 config 继承同
                            # saver；编译期挂子图在主壳嵌套调用下被 config patch
                            # 覆盖为 no-op，行为探针实证——见 ThreadScheduler 注）。
                            "checkpoint_ns": "",
                            **(
                                {
                                    CONFIG_KEY_CHECKPOINTER: checkpointer,
                                }
                                if checkpointer is not None
                                else {}
                            ),
                            # R14② 跨子图透传：进程级取消标志 dict **引用**注入（非拷贝）——
                            # guards 节点边界 pop_cancel_flag 跨主图壳→子图后仍感知同一标志
                            "cancel_flags": self._cancel_flags,
                            "model_mapping": dict(ctx.mapping_payload),
                            "search_chain": search_chain,
                            "read_chain": read_chain,
                            # 评测轮捕获缝（s1 D5）：sink 激活 → duck-typing 代理记录
                            # 工具步骤后委托真 registry；API 进程 sink=None → 原对象
                            # 直通（wrap_tools_registry None 分支恒等返回，零包装）
                            "tools_registry": wrap_tools_registry(
                                tools_registry, current_capture_sink()
                            ),
                            # 探针注入缝（s4/D10）：评测进程 set_tool_override 后可
                            # 从外部装配桩 search_chain/kb_retriever 等——API 进程
                            # 恒 None 零行为（search_chain 注入缝的外部装配通道：
                            # SearchChain 为冻结描述符不可携桩结果，经 configurable
                            # 覆盖通道装配桩面）
                            **(current_tool_override() or {}),
                            # B19：KB 检索通道（fast kb_search / deep kb_search 工具
                            # 同一 configurable 缝——get_kb_retriever 生产装配单例）
                            "kb_retriever": self._kb_retriever(),
                            # M2 批次 3（deep guards 预算/超时图内通路——cancel_flags
                            # 进程级引用注入先例同款；deep 消费、fast 节点零消费零影响）：
                            # - usage_collector：轮级累计 collector 引用（deep_guards 读
                            #   total()["total_tokens"] vs spec.deep.token_budget 快照）
                            # - turn_deadline：轮级 deadline 锚点（与下方 asyncio.timeout
                            #   同值同钟——deep_guards 读 remaining ≤ 30+15s（包络+裕量）
                            #   trip；
                            #   轮启动一次建立，不可节点内重建否则回路重入会重置预算）
                            "usage_collector": ctx.usage_collector,
                            "turn_deadline": TurnDeadline(timeout_s),
                            # travel 批次 4（B4-01/B4-03 评审修复——钉定书 §十.1 第三
                            # 触点随批钉正授权；deep/fast 轮零消费零影响）：
                            # - mcp_snapshot：轮内 mcp.json 快照（ctx.mcp_payload，
                            #   :5277 tools_registry.bind 同源）——travel MCP 面
                            #   （fliggy/amap/qweather G3 门 entry.enabled + conflict
                            #   r4 amap 族装载）经 configurable 注入缝取用；
                            # - travel_tool_recorder：travel 轮级 ToolCallRecorder
                            #   单实例（§7.1 观测投影供料链首环——四专家 Observation
                            #   middleware 与 travel_writer 同轮共享，聚合单份
                            #   tools_summary_compact；非 travel 轮零键零构造）。
                            "mcp_snapshot": ctx.mcp_payload,
                            **(
                                {"travel_tool_recorder": ToolCallRecorder()}
                                if is_travel_mode(ctx.mode)
                                else {}
                            ),
                        },
                        # Langfuse trace root=轮（ARCH §6.6）：trace_id=turn_id 对账、
                        # session=thread_id 经 langfuse_* metadata 键承载（v3 契约键）。
                        # 注：search_strategy 不在本 dict——rewrite 在图内判定、晚于根
                        # run 创建（v4 events_only 无事后 trace upsert），留痕走
                        # synthesis 生成 span metadata + stage extra + 轮末结构化日志
                        # （见 _log_search_strategy docstring）。
                        # usage collector 并列注入（M2 批次 1 方案 A——观测 callback 与
                        # 轮级累计 callback 同面，fast/deep 通用）
                        "callbacks": [
                            *build_turn_callbacks(
                                thread_id=thread_id,
                                turn_id=turn_id,
                                user_id=str(turn.user_id),
                                mode=str(turn.mode),
                            ),
                            ctx.usage_collector,
                        ],
                        "metadata": {
                            "langfuse_session_id": thread_id,
                            "langfuse_user_id": str(turn.user_id),
                            "langfuse_tags": [f"mode:{turn.mode}"],
                            "turn_id": turn_id,
                            "mode": str(turn.mode),
                            # M5 批次 2b（§0a 矩阵第 2 行「INFO 日志 + trace metadata
                            # 记 incognito=true」）：无痕轮 trace 留痕；非无痕轮零键
                            # （metadata 形状现状逐字节 G3）
                            **({"incognito": True} if getattr(turn, "incognito", False) else {}),
                        },
                        # ADR-M3（批次 2a）：同步 durability——终态沉淀（aupdate_state）
                        # 以最新 checkpoint 为基 fork，async 写入下输入 checkpoint 可能
                        # 未落盘即被 fork → HumanMessage 丢失、沉淀头成孤儿（配对窗口
                        # 判据失效）。sync=每 superstep 同步落盘（checkpoint 写放大
                        # 已在 ADR-M3 后果条款接受）。终态 done 不提前于 checkpoint
                        # 收口的语义亦依赖本档。
                        "durability": "sync",
                    },
                    stream_mode=["messages", "updates", "custom"],
                    subgraphs=True,
                )
                async for namespace, stream_mode, chunk in graph_stream:
                    cancel_reason = self._cancel_flags.pop(turn_id, None)
                    if cancel_reason is not None:  # 节点边界感知（打断非故障）
                        # VR-2 显式收口（批次 6 遗留④）：break 后生成器挂起不终结，
                        # 此前靠 GC/asyncgen 终结器异步调度关闭——时机不可控，底层图
                        # 任务（AsyncBackgroundExecutor 节点任务）可能继续跑满预算。
                        # aclose 在挂起点注入 GeneratorExit → AsyncPregelLoop.__aexit__
                        # 取消 in-flight 协程（langgraph 1.2.19 _runner.py 提交带
                        # __cancel_on_exit__=True；executor __aexit__ 等待收尾且重抛时
                        # 忽略 CancelledError 不外泄），取消即停成显式契约；关闭异常仅
                        # 告警不吞取消语义（canceled 收尾非故障路径不受影响）。
                        try:
                            await graph_stream.aclose()
                        except Exception as close_exc:
                            AgentLog(
                                message=f"取消收口 aclose 异常（忽略，canceled 收尾不受影响）：{close_exc!r}",
                                graph="turn_runner",
                            ).warning()
                        break
                    if stream_mode == "custom":
                        await self._translate_custom(ctx, chunk)
                    elif stream_mode == "messages" and _messages_gate(
                        ctx.mode, namespace, chunk
                    ):
                        # R14③ messages 过滤（§6.1，mode 感知——M2 批次 1）：fast 仅
                        # synthesis 增量映射 token/thinking（口径不变）；deep 仅子图
                        # 顶层 writer 帧（writer 批次 4 实装）——子代理嵌套帧与其余
                        # 节点帧零泄漏（_messages_gate 内 mode 分派）
                        await self._translate_message_chunk(ctx, chunk)
                    elif stream_mode == "updates" and not namespace:
                        # 顶层 updates 合并最终 state（answer_md/sources——子图投影回填）：
                        # 经 _merge_graph_update（errors 键按 Annotated[list, add] 增量
                        # 语义累积——deep_planner/reflect/supplement/writer/kb_gate 等
                        # 九文件同轮各发增量不丢失；其余键维持「最后一帧权威」覆盖，与
                        # 裸 .update 对非 errors 键恒等——评审修复轮 1 P1-1，变异哨兵
                        # test_main_loop_updates_branch_uses_merge_graph_update 锁死）。
                        # 节点返回空 dict → LangGraph updates 记 {node: None}（R14 实测：
                        # deep 桩 plan 节点即此形态）——None 非 state 增量，跳过不炸
                        for update in chunk.values():
                            if isinstance(update, Mapping):
                                _merge_graph_update(final_state, update)
                                # M5 批次 2b：显式「记住…」指令捕获（rewrite/planner
                                # 产出后同步调 save_explicit——§3.1；毫秒级短事务，
                                # 不占 SSE 时序；纠错第二趟重复指令由 service 精确
                                # 去重兜底；None 键跳过=零指令轮零开销 G3）
                                directive = update.get("memory_directive")
                                if directive is not None:
                                    await self._consume_memory_directive(ctx, turn, directive)
                                # M7 批次 2（REQ-075）：file_gen 信号旁路捕获
                                # （memory_directive 同款惯例——选型说明见
                                # _RunContext.file_gen_artifacts 注）：节点产出经
                                # 顶层 updates 帧进 ctx 聚合；键缺席/形态非法零
                                # 副作用（非文件轮 G3 逐字节）
                                artifacts_update = update.get("file_gen_artifacts")
                                if isinstance(artifacts_update, list) and artifacts_update:
                                    ctx.file_gen_artifacts = [
                                        dict(item)
                                        for item in artifacts_update
                                        if isinstance(item, Mapping)
                                    ]
                                # travel 批次 4（钉定书 §八③）：travel_writer trip 登记行
                                # 旁路捕获（file_gen 同款惯例——键缺席/形态非法零副作用，
                                # 非 travel 轮 G3 逐字节）
                                travel_artifacts_update = update.get("travel_artifacts")
                                if isinstance(travel_artifacts_update, list) and travel_artifacts_update:
                                    ctx.travel_artifacts = [
                                        dict(item)
                                        for item in travel_artifacts_update
                                        if isinstance(item, Mapping)
                                    ]
                                if update.get("needs_file_gen") is True:
                                    ctx.file_gen_intent = True
        except TimeoutError as exc:
            # 500301：零内容 failed+close；有部分内容（sources 已发布）→ 降级收束（timeout）
            await self._fail_turn(
                ctx,
                code="500301",
                message="轮次执行超时，请稍后重试",
                exc=exc,
                query_type=_terminal_query_type(),
            )
            return
        except SearchChainUnavailable as exc:
            # 全源失败短路（ARCH §4.1 A1 情形 3）：error 事件由 TurnRunner 出（500201）
            await self._fail_turn(
                ctx,
                code="500201",
                message="全部搜索源不可用，请稍后重试",
                exc=exc,
                query_type=_terminal_query_type(),
            )
            return
        except SynthesisFallback as exc:
            # 兜底产出收束（v1.59 增量 A）：fused 非空的 synthesis 终局失败（重试耗尽 /
            # 窗闸 / TurnDeadline 放弃 / 不可重试类）——节点已产出 digest/partial 并发
            # stage(write,done,extra.fallback)，此处零 error 事件直接落 degraded（api.md §7.4）。
            await self._finish_synthesis_fallback(
                ctx,
                exc,
                query_type=_terminal_query_type(),
            )
            return
        except SynthesisError as exc:
            # 500101 语义收窄（v1.59）后仅零源轮可达：零内容收束（error 后直接关闭、
            # 不发 done，failed 终态经 §2.5 对账）。fused 非空轮的终局失败走上一分支
            # 兜底——本分支的 sources_count>0 形态是节点契约外的防御路径（真出现时仍
            # 按「有部分内容」降级收束，保留来源可见性）。
            if ctx.sources_count == 0:
                await self._fail_turn(
                    ctx,
                    code="500101",
                    message="综合生成失败，请稍后重试",
                    exc=exc,
                    query_type=_terminal_query_type(),
                )
                return
            await self._finish_degraded_with_error(
                ctx, code="500101", message="综合生成失败，请稍后重试", exc=exc,
                degraded_reason=None,  # 枚举（timeout/budget/source_failure）外不上报
                query_type=_terminal_query_type(),
            )
            return
        except TurnCanceledSignal as exc:
            # guards 节点边界感知（R14② 跨子图透传实装）：子图节点入口 pop 命中取消标志
            # 后上抛的信号——取消非故障，canceled 收尾（非 error 路径；reason 随信号透传）
            await self._finish_canceled(
                turn_id,
                thread_id,
                reason=exc.reason,
                source_count=ctx.sources_count,
                stages=ctx.stages,
                # 评审第 2 轮 F2 残余：阶段 2 流内取消（带审批轮最常见取消路径）
                # 同样扣除 awaiting 时长（api.md §2.5 扣除口径不限 completed）
                duration_offset_ms=ctx.awaiting_ms,
                # 终验 P2：流中取消（rewrite/planner 已完成）同样落题型
                query_type=_terminal_query_type(),
                thinking_segments=ctx.thinking_segments,
            )
            self._nudge_thread(thread_id)
            return
        except ContentRejectedError as exc:
            # 内容安全拒绝（B13，api.md §0 v1.23 错误码 403002）：Layer 1（主图壳
            # pre_route）与 Layer 2（rewrite|planner safety 初判）同形上抛——两层均在
            # 检索发生前短路，拒绝轮恒零 sources → _fail_turn 走零内容二分：failed +
            # error(403002) + close_channel、无 done（api.md §7.2「直接关闭」口径）。
            # 拒绝非服务端故障：结构化留痕只记 layer/category（reply 仅记长度），不含
            # query 原文——被拒内容本身可能携带 PII/敏感词，日志面防二次泄漏；
            # error.message = 类别化拒答话术（AI 话术），reply 空时任默认文案兜底；
            # stage_key 按契约钉死 rewrite|plan|intake（api.md §7.2/§7.4 v1.23、
            # data-model §1.3；v1.68 travel 臂钉注——travel 轮 pre_route 拒答=intake）：
            # Layer 1 pre_route 按 mode 取首 stage（first_stage_key_for_mode 单点：
            # fast=rewrite / deep=plan / travel=intake，与 safety_check._reject 的
            # failed 帧合档键同源——travel 批次 2 残雷收敛）、Layer 2 同名映射。
            stage_key = {"rewrite": "rewrite", "planner": "plan"}.get(exc.layer) or (
                first_stage_key_for_mode(ctx.mode)
            )
            AgentLog(
                message=(
                    f"内容安全拒绝：layer={exc.layer} category={exc.category} "
                    f"reply_chars={len(exc.reply)}"
                ),
                graph="turn_runner",
            ).warning()
            await self._fail_turn(
                ctx,
                code="403002",
                message=exc.reply if exc.reply else "内容安全拒绝",
                exc=exc,
                stage_key=stage_key,
                query_type=_terminal_query_type(),
            )
            return
        except Exception as exc:
            await self._fail_turn(
                ctx,
                code="500001",
                message="内部错误",
                exc=exc,
                query_type=_terminal_query_type(),
            )
            return
        self._cancel_flags.pop(turn_id, None)  # 防御：清理运行中登记的残留标志
        try:
            # 评测轮终态捕获（s1 D5）：astream 循环结束后、finish 分发前——API 进程
            # sink=None 零行为（current_capture_sink 直 None 短路）；评测进程经
            # contextvar 注入 sink 后在此收 (turn_id, final_state) 判分输入
            _capture_sink = current_capture_sink()
            if _capture_sink is not None:
                _capture_sink.record(turn_id, final_state)
            if cancel_reason is not None:
                await self._finish_canceled(
                    turn_id,
                    thread_id,
                    reason=cancel_reason,
                    source_count=ctx.sources_count,
                    stages=ctx.stages,
                    # 评审第 2 轮 F2 残余：事件边界 break 收尾面同样扣除 awaiting 时长
                    duration_offset_ms=ctx.awaiting_ms,
                    # 终验 P2：事件边界取消（rewrite/planner 已完成）同样落题型
                    query_type=_terminal_query_type(),
                    thinking_segments=ctx.thinking_segments,
                )
                self._nudge_thread(thread_id)
                return
            if resume is not None and resume.get("approval_choice") == "kb_only":
                # B22 kb_only 阶段 2 search 段合档（评审 medium#4(a)）：无 web/kb Send——
                # 恢复入口 running 帧在此配对 done（timing.stages 收口 search 条目，
                # §2.5 回看时间线与非门轮一致）；web 形态由 web_search 副本自持 done。
                # **fast 专属（批次 4 第四段评审前置修复）**：deep kb_only 零候选注入
                # 通道（merge_dedupe/candidates 不存在于 deep 面），该 done 帧泄入 deep
                # 轮=无 running 配对的孤儿帧+fast 语义 detail——mode 门控与 :3654 running
                # 发射同款；deep 侧 search 事件面归 research/supplement 节点自持
                if fast_mode:
                    search_done: dict[str, Any] = {
                        "stage_key": "search",
                        "status": "done",
                        "detail": "KB 门内候选注入",
                    }
                    await self._publish_and_persist(ctx, "stage", search_done)
                    self._absorb_stage(ctx, search_done)
            elif final_state.get("kb_gate_action") == "pure_kb" and fast_mode:
                # REQ-073/A59 门三段置信带 pure 直答（zone-OQ-08）：门节点已发
                # stage(search,running,label=检索知识库)、零 web/kb Send——流收尾在此配对
                # done（与 kb_only 阶段 2 恢复同形）。fast 专属（deep 无 candidates 注入面）。
                search_done_pure: dict[str, Any] = {
                    "stage_key": "search",
                    "status": "done",
                    "detail": "KB 门内候选注入",
                }
                await self._publish_and_persist(ctx, "stage", search_done_pure)
                self._absorb_stage(ctx, search_done_pure)
            if is_travel_mode(ctx.mode) and str(final_state.get("intake_action") or "") == "await":
                # travel intake 门挂点（批次 5——route_after_intake 挂点臂 intake_wait
                # END）：turn_intakes 行落库→turn 置 awaiting→intake_requested 发布→
                # 协程释放（SSE 仅心跳——api.md §2.5 awaiting 语义③；两阶段执行）
                await self._finish_intake_awaiting(ctx, final_state)
                return
            if is_travel_mode(ctx.mode) and isinstance(
                final_state.get("trip_gate_payload"), Mapping
            ):
                # travel trip_approval 门挂点（批次 5——route_after_conflict 挂点臂
                # trip_approval_wait END）：turn_approvals 行复用（gate_payload=
                # {schema_version:2, kind:"trip_approval", …}——R-T6 零 DDL）→
                # approval_requested(gate_kind) 发布→协程释放
                await self._finish_trip_approval_awaiting(ctx, final_state)
                return
            if is_travel_mode(ctx.mode) and str(final_state.get("intake_action") or "") != "await":
                # travel 轮 intake 审计面（§1.24 passthrough——「门判了零缺项」可查，
                # §1.20 no_hit 留痕先例；挂起/复检回挂轮行已在档零重复；non_travel
                # 守门轮/缺项直通退化轮不落行）
                await self._persist_intake_passthrough_row(ctx, final_state)
            # B22 门轮 rewrite 条目 extra.hitl 补写（timing 面 gate_ms 观测，评审 R2）——
            # 非门轮 no-op；awaiting 挂起快照/终态落库两路共用
            _merge_gate_hitl_extra(ctx, final_state)
            # v1.46 override 轮留痕补写（机制同上——SSE/turn_events 帧照发，
            # timing.stages 条目 extra.hitl 由本函数承载 §2.5 重建面；非 override 轮 no-op）
            _merge_override_hitl_extra(ctx)
            if final_state.get("kb_gate_action") == "await":
                # B22 阶段 1 门判定有命中（enforce）：审批行落库→turn 置 awaiting→
                # 协程释放（零 done 零 close——SSE 连接保持仅心跳，api.md §2.5 awaiting
                # 语义③；两阶段执行 plan §3.4/ADR-019）
                await self._finish_awaiting(ctx, final_state)
                return
            if final_state.get("kb_gate_action") == "web_only":
                # B22 web 直达轮审计行（data-model §1.20「web 直达轮亦落一行（轻量无
                # 载荷）」——R28 最坏失效〔KB 有答案却被静默跳过〕的事后追查依据；
                # 图一次跑完不中断，行随终态流程并行落库，评审 high#2）
                await self._persist_gate_audit_row(
                    ctx, final_state, row_status="no_hit"
                )
            elif final_state.get("kb_gate_action") == "pure_kb":
                # REQ-073/A59 门三段置信带 pure 直答轮审计行（zone-OQ-05）：系统静默
                # 替用户选了 KB（R28 同类事后无处可查风险面）——enforce 下 pure 轮落一行
                # status=pure_kb 供抽样；载荷为审计形态（含 zones 键）；REST §2.5 对该
                # 行不投影 approval 键（zone-OQ-07，前端零改动）。轮照常 completed。
                await self._persist_gate_audit_row(
                    ctx, final_state, row_status="pure_kb"
                )
            elif "kb_gate_verdict" in final_state:
                # shadow 观测态审计行（data-model §1.20 六态含 shadow——行为一律现状
                # hybrid，行承载 hits_summary/previews 供噪声地板 T 标定〔hitl-OQ-17〕
                # 与弹窗率观测；门 hybrid 回落〔通道失败/异常/竞态防御〕无 verdict 不落行）
                await self._persist_gate_audit_row(
                    ctx, final_state, row_status="shadow"
                )
            await self._finish_completed(
                ctx, final_state, query_type=_terminal_query_type()
            )
        except Exception as exc:
            # 收尾段兜底（P0 轮僵尸面）：挂门开行/终态落库等收尾异常不得外泄为
            # 未处理栈（后台任务崩、轮永卡 running）——统一走 _fail_turn 收口
            # failed + error + close_channel（终态已落则 _persist_terminal 返回
            # None 零重复事件）。
            await self._fail_turn(
                ctx,
                code="500001",
                message="内部错误",
                exc=exc,
                query_type=_terminal_query_type(),
            )

    def _maybe_extend_file_gen_envelope(
        self, ctx: _RunContext, business: Mapping[str, Any]
    ) -> None:
        """M7 包络扩展（REQ-075/OQ-61：轮包络=正文包络+`turn_extra_timeout_s`）：
        消费到 `stage(file_gen, running)` 开档帧时把轮级 deadline 延长键值秒。

        - reschedule 语义=**绝对时刻**（asyncio.timeout handle）——取当前 deadline
          （`when()`）+ 增量（节点在正文之后、帧到达即 deadline 余量不足的真实窗口）；
        - 键缺失/0/非法=零行为（G3 缺省逐字节——timeout_s 域 0~300，0=不延长合法值）；
        - handle 缺席（图外直跑形态）/已过期（RuntimeError——超时收尾竞态）静默跳过，
          不与超时收尾竞争；file_gen running 帧每轮恰一次（auto_retry 在节点内），
          无重复延长面。
        """
        if (
            business.get("stage_key") != "file_gen"
            or business.get("status") != "running"
        ):
            return
        section = (
            ctx.spec_payload.get("file_gen")
            if isinstance(ctx.spec_payload, Mapping)
            else None
        )
        extra_s = 0.0
        if isinstance(section, Mapping):
            raw_extra = section.get("turn_extra_timeout_s")
            if isinstance(raw_extra, (int, float)) and not isinstance(raw_extra, bool):
                extra_s = float(raw_extra)
        if extra_s <= 0:
            return
        handle = ctx.timeout_handle
        if handle is None:
            return
        try:
            handle.reschedule(handle.when() + extra_s)
        except RuntimeError:
            # handle 已过期/已收口（超时收尾竞态）——静默跳过（轮超时路径照常）
            return

    async def _translate_custom(self, ctx: _RunContext, payload: dict[str, Any]) -> None:
        """custom 信号 → SSE 事件（一对一翻译；未知类型告警忽略）。

        token/thinking 主流不在 custom 域（§6.1：仅 messages 流映射）；custom 流承载
        stage/sources/images（落库）+ context_compact（M2 批次 1——**publish-only
        不落 turn_events**，api.md §7.2 v1.3「压缩观测走 Langfuse；ADR-003 第 4 条
        子集不变」，仅 deep 产生；EventBus 内存缓冲重放承担断线重放边界）+
        **fallback_token（v1.59 增量 A：synthesis digest 整块 mechanical 兜底——单事件
        承载完整来源速览，publish-only 同 messages 流 token 口径）**+
        **thinking（v1.54 增量，B23/OQ-49：deep planner/reflect 节点内一次性全文
        delta——非流式节点 reasoning 在节点返回后整块发射；publish-only 同 messages
        流 delta 口径，进同一阶段段缓冲，轮终态聚合帧照常）**+
        **thinking_reset（B23 修复轮 F1：内部控制信号——synthesis 重试新尝试开始即
        丢弃该段缓冲；零 SSE 事件、不落库）**+
        **rerank_scores（REQ-071：内部控制信号——fuse_rerank 分值与紧随的 sources
        批次 index 对位，仅落库 sources.rerank_score；零 SSE 事件、不落库）**。
        """
        ptype = payload.get("type")
        business = {k: v for k, v in payload.items() if k != "type"}
        if ptype == "stage":
            # M4 批次 3：rewrite/plan done 帧 extra.vision 补写（观测载体三键——
            # _merge_gate_hitl_extra 补写先例同构；ctx.vision_extra 缺席 no-op=G3）
            _merge_vision_stage_extra(ctx, business)
            self._maybe_extend_file_gen_envelope(ctx, business)
            self._absorb_stage(ctx, business)
            await self._publish_and_persist(ctx, "stage", business)
            # v1.13 盘点轮：rewrite done 判出 recall 且图前候选成立 → 改写
            # turns.memory_hits（发布后短事务；不发第二个 memory 事件）
            await self._maybe_rewrite_inventory_memory_hits(ctx, business)
        elif ptype == "rerank_scores":
            # REQ-071：内部信号（零 SSE、不落库）——暂存待紧随的 sources 批次消费；
            # 畸形载荷丢弃（无分=null，不阻断轮）
            scores = business.get("scores")
            ctx.pending_rerank_scores = scores if isinstance(scores, list) else None
        elif ptype == "sources":
            batch = business.get("batch") or []
            await self._publish_and_persist(
                ctx,
                "sources",
                business,
                sources_batch=batch,
                rerank_scores=ctx.pending_rerank_scores,
            )
            ctx.pending_rerank_scores = None
            ctx.sources_count += len(batch)
        elif ptype == "images":
            await self._publish_and_persist(ctx, "images", business)  # B2 桩不发；翻译面预留
        elif ptype == "thinking":
            # v1.54（OQ-49）：节点内 custom thinking（plan/reflect）→ SSE thinking delta
            # 帧（stage_key 必填；值域外丢弃 + 告警——不把脏值发给前端 / 不入缓冲）
            await self._publish_thinking_delta(
                ctx,
                str(business.get("delta") or ""),
                stage_key=business.get("stage_key"),
            )
        elif ptype == "thinking_reset":
            # B23 修复轮 F1：内部缓冲重置控制信号（**零 SSE 事件、不落库**）——
            # synthesis 重试新尝试开始即清空该段缓冲（聚合帧只留最终成功尝试的 reasoning）
            reset_key = business.get("stage_key")
            if isinstance(reset_key, str) and reset_key in _THINKING_STAGE_KEYS:
                _discard_thinking_segment(ctx, reset_key)
            else:
                AgentLog(
                    message=f"忽略 thinking_reset：stage_key 非法或缺失（{reset_key!r}）",
                    graph="turn_runner",
                ).warning()
        elif ptype == "fallback_token":
            # v1.59 增量 A：synthesis digest 整块 token（零 LLM 机械兜底——single-event
            # 承载完整来源速览 markdown，非逐字流；api.md §7.2 v1.25 token 注）。与
            # messages 流 token 同口径 publish-only（ADR-003 第 4 条不入 turn_events），
            # 前端既有拼接渲染零新路径。**深桩期 custom `token` 不在此列**——维持既有
            # 「未知信号丢弃」行为（B2 桩契约零变化，test_r14 锁死）。
            await self._publish_only(ctx, "token", {"delta": str(business.get("delta") or "")})
        elif ptype == "context_compact":
            # publish-only（api.md §7.2 v1.3）：不入 turn_events 落库子集
            # （db/models/turn_event.py event_type 注释口径不变）；seq 照常盖章占号
            # ——重放语义（Last-Event-ID 早于 compact 旧游标失效）由该 seq 承载
            await self._publish_only(ctx, "context_compact", business)
        else:
            AgentLog(
                message=f"忽略未知图内信号类型：{ptype!r}", graph="turn_runner"
            ).warning()

    async def _translate_message_chunk(self, ctx: _RunContext, chunk_pair: Any) -> None:
        """messages 帧 → token/thinking（按帧读 .content——R8：禁止聚合后再过 blocks）。

        v1.52（B23）：thinking delta 帧增 `stage_key`（门控放行节点恒 `write`——由
        节点→stage_key 映射表得出，不透传 langgraph_node）；同帧增量进阶段段缓冲。
        """
        message = chunk_pair[0] if isinstance(chunk_pair, tuple) else chunk_pair
        for kind, delta in self._extract_deltas(message):
            if kind == "thinking":
                await self._publish_thinking_delta(
                    ctx, delta, stage_key=_MESSAGES_THINKING_STAGE_KEY
                )
            else:
                await self._publish_only(ctx, kind, {"delta": delta})

    async def _publish_thinking_delta(
        self, ctx: _RunContext, delta: str, *, stage_key: Any
    ) -> None:
        """thinking delta 帧发布 + 阶段段缓冲（B23：messages 流与节点内 custom 共用）。

        - `stage_key` 值域外/缺失 → 丢弃 + 告警（不发事件、不入缓冲——脏值不得泄前端）；
        - 空 delta 静默跳过（同既有 `_extract_deltas` 空值口径）；
        - **publish-only**：delta 帧不入 turn_events（ADR-003 第 4 条，api.md §7.1）。
        """
        if not isinstance(stage_key, str) or stage_key not in _THINKING_STAGE_KEYS:
            AgentLog(
                message=f"丢弃 thinking delta：stage_key 非法或缺失（{stage_key!r}）",
                graph="turn_runner",
            ).warning()
            return
        if not isinstance(delta, str) or not delta:
            return
        # 长度帽（B23 修复轮 F1）：缓冲累积到 64 KiB 后不再追加（防无限增长），
        # 标记 truncated 供收口聚合帧携带；**delta 帧照常发布**——流式展示面零变化，
        # 截断只作用聚合/落库面（终态由聚合帧整体替换收敛）。
        used = ctx.thinking_buffer_chars.get(stage_key, 0)
        if used < _THINKING_SEGMENT_MAX_CHARS:
            ctx.thinking_buffers.setdefault(stage_key, []).append(delta)
            used += len(delta)
            ctx.thinking_buffer_chars[stage_key] = used
            if used > _THINKING_SEGMENT_MAX_CHARS:
                ctx.thinking_truncated[stage_key] = True
        else:
            ctx.thinking_truncated[stage_key] = True
        await self._publish_only(
            ctx, "thinking", {"delta": delta, "stage_key": stage_key}
        )

    @staticmethod
    def _extract_deltas(message: Any) -> list[tuple[str, str]]:
        """单帧增量化：reasoning_content → thinking；str content / text 块 → token；
        thinking / reasoning 内容块 → thinking（R8 ReasoningChatModel v1 块形态实测
        为 `type='reasoning'` 键 `reasoning`——批次 5 R14① 探针）。空 delta 跳过。"""
        out: list[tuple[str, str]] = []
        kwargs = getattr(message, "additional_kwargs", None) or {}
        reasoning = kwargs.get("reasoning_content")
        if reasoning:
            out.append(("thinking", str(reasoning)))
        content = getattr(message, "content", None)
        if isinstance(content, str):
            if content:
                out.append(("token", content))
        elif isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "text" and block.get("text"):
                    out.append(("token", str(block["text"])))
                elif btype == "thinking" and block.get("thinking"):
                    out.append(("thinking", str(block["thinking"])))
                elif btype == "reasoning" and block.get("reasoning"):
                    out.append(("thinking", str(block["reasoning"])))
        return out

    def _absorb_stage(self, ctx: _RunContext, business: dict[str, Any]) -> None:
        """stage 信号 → turns.timing.stages 配对聚合（running 开档 / done·failed 合档）。

        §7.2 可选业务字段 progress/detail/extra 随合档写入条目（评审 P2——
        此前被丢弃，B3 图一发即静默丢失）：extra 经 get_turn_detail 透传给
        §2.5 stages[].extra；detail 同样经 get_turn_detail 透传 §2.5
        stages[].detail（M4 批次 1 A11：failed 帧话术回看面）；progress 留档
        timing 供审计（§2.5 面未冻结其字段）。
        """
        key = str(business.get("stage_key", ""))
        status = str(business.get("status", ""))
        now = datetime.now(UTC)
        # decision 分歧采集暂存（§1.21 / 方案 §3.1，旁路纯内存零 IO）：shadow 双跑轮的
        # rewrite done 帧暂存 extra 整体（含 decision_shadow 观测子字典 + 可能的
        # fallback 键——light 兜底排除在采集端判读）。**取最后一帧**（B19 纠错趟 rewrite
        # 再跑一次 decision，末帧与 final_state 同趟配对）。与下方 running/done 开合档
        # 解耦（不依赖 running 开档——纠错趟无重复 running）。
        if key == "rewrite" and status == "done":
            extra = business.get("extra")
            if isinstance(extra, Mapping) and extra.get("decision_source") == "shadow":
                if isinstance(extra.get("decision_shadow"), Mapping):
                    ctx.rewrite_shadow_extra = dict(extra)
                    ctx.rewrite_shadow_done_count += 1
        if status == "running":
            ctx.stage_started[key] = now
            if business.get("label"):
                ctx.stage_label[key] = str(business["label"])
            return
        started = ctx.stage_started.pop(key, None)
        if started is None:
            return
        entry: dict[str, Any] = {
            "stage_key": key,
            "status": status,
            "started_at": started.isoformat(),
            "ended_at": now.isoformat(),
            "duration_ms": int((now - started).total_seconds() * 1000),
        }
        label = ctx.stage_label.pop(key, None)
        if label:
            entry["label"] = label
        for name in ("progress", "detail", "extra"):
            if name in business:
                entry[name] = business[name]
        ctx.stages.append(entry)
        # B23/REQ-070（v1.52）：阶段段收口 → 思考缓冲并入 thinking_segments（段序与
        # 本条 stages 条目同序——done 帧若无配对 running（reflect 首轮 sufficient 短路）
        # 上面已早退、不产条目亦不收口，思考内容仅存于 SSE delta 帧（如实口径）。
        _finalize_thinking_segment(ctx, key)

    async def _fail_turn(
        self,
        ctx: _RunContext,
        *,
        code: str,
        message: str,
        exc: Exception | None = None,
        stage_key: str | None = None,
        query_type: str | None = None,
    ) -> None:
        """失败路径（api.md §7.2 v1.10 error 收束两句）：

        - **有部分内容**（sources 已发布）→ error + done(finish=degraded) +
          turns.status=degraded（§7.1 例外把 failed 终态限定为「失败且无部分内容」）；
        - **零内容** → error + turns.status=failed + close_channel（「直接关闭」口径）。

        `stage_key`：error 帧定位失败时间线节点（缺省 None 沿既有口径）；403002
        内容安全拒绝按契约派生 rewrite|plan（api.md §7.2/§7.4 v1.23），其余错误码
        不传（时间线节点未必有对应失败点，维持 None 不误导前端时间线）。
        `query_type`（v1.24 落痕）：有 final_state 的失败面传入（2.5 可读题型——
        rewrite 后失败轮仍留痕）；装载段失败（final_state 未建）缺省 None=不改列值。

        条件落库先行：终态竞态落败（并发取消已收口）→ 不发 error、不 close——
        winner 的 done 已把流收口，失败方零事件退出。
        """
        if ctx.sources_count > 0:
            # 已发布 sources 即在失败前有部分内容（timeout 500301 / 搜索链 500201 /
            # 未知异常 500001 同款）——降级收束。**LLM 重试耗尽 500101 收窄后不在此列**
            # （v1.59：仅零源轮发射——零源路径恒零 sources，不进入本分支；fused 非空轮
            # 走 _finish_synthesis_fallback 兜底产出收束）
            degraded_reason = "timeout" if code == "500301" else None  # 枚举内才上报
            await self._finish_degraded_with_error(
                ctx,
                code=code,
                message=message,
                exc=exc,
                degraded_reason=degraded_reason,
                stage_key=stage_key,
                query_type=query_type,
            )
            return
        AgentLog(message=f"轮次执行失败：{message}", graph="turn_runner").error(exc)
        error_payload: dict[str, Any] = {
            "code": code,
            "message": message,
            "stage_key": stage_key,
        }
        outcome = await self._persist_terminal(
            ctx.turn_id,
            status="failed",
            error=error_payload,
            stages=ctx.stages,
            # 评审 medium#2/F2：failed 终态同样扣除 awaiting 时长（口径不限 completed）
            duration_offset_ms=ctx.awaiting_ms,
            query_type=query_type,
        )
        if outcome is None:
            return
        # B23/REQ-070（v1.52）：思考链聚合帧 flush（恒早于 error——零内容 failed 轮
        # 通常无已收口 write 段，防御性统一调用：缓冲空零事件）
        await self._flush_thinking_aggregates(ctx)
        await self._publish_and_persist(ctx, "error", error_payload)
        await self._bus.close_channel(ctx.turn_id)
        self._nudge_thread(ctx.thread_id)
