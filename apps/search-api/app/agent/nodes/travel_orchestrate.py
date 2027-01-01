"""travel_orchestrate 真件（create_deep_agent 统筹装配——钉定书 §四；REQ-079/M8/ADR-026）。

装配形态（§四逐字，deep_research.py:1379-1385 先例 + 立项 §3.8 源码钉正转录）：

    agent = create_deep_agent(
        model=main_model,                       # build_chat_model(resolve_chat_alias)
        tools=[],                               # task（SubAgentMiddleware 自带）+ read_file（FS 收窄）
        subagents=四专家,                        # [{"name","description","runnable": gate.runnable()}]
        system_prompt=orchestrator_prompt,      # render_prompt(resolve_prompt("travel.expert.orchestrator"),
        middleware=[FilesystemMiddleware(...)], #   {brief_block, domains_block})；FS 收窄 tools=["read_file"]
    )
    agent_config["recursion_limit"] = spec.travel.orchestrate.recursion_limit（缺省 40）

护栏面：
- **FS 收窄**（§四必交付护栏）：暴露工具集恰为 {task, read_file}——写工具结构性零
  暴露（test_travel_orchestrate_guard.TestFsNarrowingGuard 锁死；read_file 必留=
  FS 大结果驱逐回读通道 ARCH §4.4）；
- **双闸**：步数闸 recursion_limit（spec.travel.orchestrate.recursion_limit，§6.1
  键面 A 路批次 4 落位）+ 预算闸（TravelExpertGate task 前查 configurable
  usage_collector——travel_experts 件承载）；
- **反思重派**（§四）：重派决策由统筹 LLM 依 system prompt 重派纪律做出；机械上限
  由 TravelExpertGate 兜底（同域第 1+redispatch_max 次拒绝——确定性，不依赖模型自觉）；
- **失败隔离**（§四）：单域异常→failed:true 占位卡不阻塞全域（gate 内合成）；统筹
  主循环异常→errors 留痕 orchestrator_failed、已收卡照常汇总（_SubagentGate 先例）；
- **G3 缝=执行面注入**（批次 2 既有口径）：``configurable["search_chain"]`` 非
  SearchChain（direct ainvoke 桩环境/关闸期）→ 批次 2 直通退化形态（帧/产出与桩轮
  逐字节一致——test_travel_stub_graphs 零改动保持绿；§十.2 关闸期零外部行为差异）；
- **汇总**（§四节点回写）：travel_domain_cards（gate.outcome 缝收卡）→ TripPlan
  汇总（bbox=已收卡坐标包络确定性推导；目的地+ISO 日期可解析才装配——反编造铁律，
  不可定 → travel_plan={} + errors 留痕 plan_deferred；空域→占位标注进 disclosures）；
  落盘即持久化在 gate（OQ-16 写侧，persist_domain_card）。

unit 锁：test_travel_orchestrate_guard.py。
"""

import asyncio
import re
from collections.abc import Mapping
from datetime import date as _date
from datetime import timedelta
from typing import Any, cast

from deepagents import create_deep_agent
from deepagents.backends import StateBackend
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.subagents import SubAgent, create_sub_agent
from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from pydantic import ValidationError

from app.agent.graphs.signals import emit_stage
from app.agent.guards import TurnCanceledSignal
from app.agent.llm import build_chat_model, resolve_chat_alias
from app.agent.observability import with_eval_metadata
from app.agent.prompts import render_prompt, resolve_prompt
from app.agent.tools.registry import SearchChain
from app.agent.tools.travel.guards import TRAVEL_ROLES
from app.agent.tools.travel.toolkit import build_travel_tools
from app.agent.travel_middleware import (
    TOOL_RECORDER_CONFIG_KEY,
    ToolCallRecorder,
    assemble_expert_middleware,
)
from app.agent.nodes.travel_experts import EXPERT_DESCRIPTIONS, TravelExpertGate, travel_expert_spec
from app.core.logger import AgentLog, redact_secret_query, sanitize_log_text
from app.schemas.trip import (
    Archetype,
    AttractionCard,
    BBox,
    Budget,
    BudgetItem,
    DayPlan,
    Destination,
    DiningCard,
    GeoPoint,
    HotelCard,
    Pace,
    PriceInfo,
    Provenance,
    Slot,
    SpecialtyCard,
    TransportCard,
    TripPlan,
)

__all__ = ["travel_orchestrate"]

#: 统筹 recursion_limit 缺省（spec.travel.orchestrate.recursion_limit 提案值——§十.1
#: 本地回落纪律，禁直读 config_center）
DEFAULT_ORCHESTRATE_RECURSION_LIMIT: int = 40

#: ISO 日期提取（brief travel_dates 值面→TripPlan 起止日；缺足两枚=不可定→plan 诚实缺席）
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

#: 中文月日提取（intake L0 cn_range 产值形态「5月1日到5月3日」——无年份，取最近
#: 可达成行年份并写入 assumptions 如实标注；显式年份「2026年5月1日」优先取原文年份
#: 且不再视为年份推断（反编造铁律；TripPlan DateString 需 ISO 承载））
_CN_MD_RE = re.compile(r"(?:(\d{4})\s*年\s*)?(\d{1,2})月(\d{1,2})[日号]")

#: 中文日期显式年份判据（「2026年」形态——命中即不追加「年份未明示」假设）
_CN_EXPLICIT_YEAR_RE = re.compile(r"\d{4}\s*年")

#: 金额单位换算表（与 intake L0 budget 正则单位集同源：万/元/块/k——P1/P2-5 共用
#: 单一 helper，零两实现漂移）
_AMOUNT_UNITS: dict[str, float] = {"万": 10000.0, "k": 1000.0, "元": 1.0, "块": 1.0}

#: 金额 token（数字 + 可选单位；千分位逗号由采集 helper 先剥）
_AMOUNT_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(万|元|块|k)?")

#: stated 预算对比币种缺省（brief 预算字段未携带币种——按 CNY 求和评估 overage）
_STATED_BUDGET_CURRENCY: str = "CNY"

#: 星期标注（DayPlan.weekday 展示面；冲突引擎按 date 重算不采信自报值）
_WEEKDAY_NAMES: tuple[str, ...] = (
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
)

#: pace 密度参考上限（同 TravelConflictSpec.density_limits 内置缺省——无日期卡分配
#: 时按此容量排入，避免人为制造超密度冲突；有日期卡仍按事实日期落位、超限交 r3）
_PACE_SLOT_LIMITS: dict[str, int] = {"leisurely": 3, "standard": 4, "compact": 5}

#: brief pace 值映射（自由文本 → TripPlan.pace 三值；未命中回落 standard）
_PACE_ALIASES: dict[str, Pace] = {
    "leisurely": "leisurely",
    "slow": "leisurely",
    "轻松": "leisurely",
    "悠闲": "leisurely",
    "宽松": "leisurely",
    "慢节奏": "leisurely",
    "compact": "compact",
    "tight": "compact",
    "紧凑": "compact",
    "特种兵": "compact",
    "standard": "standard",
    "normal": "standard",
    "适中": "standard",
    "标准": "standard",
}

#: 到达日进城可用时刻后的换乘缓冲（同 TravelConflictSpec.min_transfer_buffer_min 缺省 15）
_TRANSFER_BUFFER_MIN: int = 15

#: 逐日 slot 骨架时刻（09:00 起每 120min 一档；到达日按同一锚点整体后移）
_SLOT_BASE_START_MIN: int = 9 * 60
_SLOT_STEP_MIN: int = 120
_SLOT_LAST_MIN: int = 22 * 60
_SLOT_DURATION_MIN: int = 90
_SLOT_BUFFER_MIN: int = 15


def _travel_section(state: Mapping[str, Any]) -> dict[str, Any]:
    """spec.travel 节（结构非法视同缺失——guard 不抛口径）。"""
    spec = state.get("spec") if isinstance(state, Mapping) else None
    section = spec.get("travel") if isinstance(spec, Mapping) else None
    return section if isinstance(section, dict) else {}


def _recursion_limit(section: Mapping[str, Any]) -> int:
    """spec.travel.orchestrate.recursion_limit 解析（非法/非正回落缺省 40——不抛）。"""
    orchestrate = section.get("orchestrate")
    raw = orchestrate.get("recursion_limit") if isinstance(orchestrate, Mapping) else None
    try:
        value = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_ORCHESTRATE_RECURSION_LIMIT
    return value if value >= 1 else DEFAULT_ORCHESTRATE_RECURSION_LIMIT


#: 提示词防御截断帽（评审 P2-h 注入面兜底——intake_overrides/answers 值链路无
#: 长度帽〔数值钉字归契约批〕，本投影侧对单值/数组项做防御性截断，prompt token
#: 放大面兜底；纯提示词投影内部值，零契约语义）
_BRIEF_VALUE_CAP = 500
_BRIEF_LIST_ITEM_CAP = 10


def _brief_block(brief: Mapping[str, Any]) -> str:
    """intake brief → 结构化摘要块（orchestrator/expert 提示词 {brief_block} 占位符供料）。

    确定性模板：fields 逐行 ``- <key>: <value>`` + 缺项行 + assumptions 行——
    零 LLM 零外呼（intake 已抽好，本函数只做投影）；单值 >500 字符截断、数组
    >10 项截断（防御帽——值域虽经服务层校验，历史/热更载荷防御兜底）。
    """
    fields = brief.get("fields")
    lines: list[str] = []
    if isinstance(fields, Mapping):
        for key, entry in fields.items():
            value = entry.get("value") if isinstance(entry, Mapping) else entry
            if isinstance(value, list):
                value = "、".join(str(item) for item in value[:_BRIEF_LIST_ITEM_CAP])
            else:
                value = str(value)
            lines.append(f"- {key}: {value[:_BRIEF_VALUE_CAP]}")
    missing = brief.get("missing_fields")
    if isinstance(missing, list) and missing:
        lines.append("- 缺项: " + "、".join(str(m) for m in missing))
    assumptions = brief.get("assumptions")
    if isinstance(assumptions, list) and assumptions:
        lines.append("- 假设: " + "；".join(str(a) for a in assumptions))
    return "\n".join(lines) if lines else "（brief 为空）"


def _disclosure_line(outcome: Mapping[str, Any]) -> str:
    """占位域 → disclosures 出票标注行（§四「空域=占位卡进 disclosures」）。"""
    domain = str(outcome.get("domain") or "")
    return f"「{domain}」域未验证（{domain} 专家失败/缺失——本轮出票含该域占位标注）"


def _resolve_dates(dates_value: str) -> tuple[str, str] | None:
    """brief travel_dates 值面 → (startDate, endDate) ISO 对（确定性、零编造年份入档）。

    - ISO 形态优先（值面含 ≥2 枚 ISO 日期——取序首/序尾）；
    - 中文月日回落（intake L0 cn_range 产值「5月1日到5月3日」）——显式年份
      「2026年5月1日」优先取原文年份（不追加年份假设）；无年份取**最近可达成行
      年份**（date<today→次年，否则当年），年份假设由调用侧写入 assumptions 如实
      标注，不静默编造；
    - 畸形月日（「2月30日」）/不可定 → None（plan 诚实缺席，不抛异常）。
    """
    iso = sorted(set(_ISO_DATE_RE.findall(dates_value)))
    if len(iso) >= 2:
        return iso[0], iso[-1]
    pairs = _CN_MD_RE.findall(dates_value)
    if len(pairs) < 2:
        return None
    today = _date.today()
    try:
        start_year_raw = pairs[0][0]
        start_month, start_day = int(pairs[0][1]), int(pairs[0][2])
        if start_year_raw:
            start_year = int(start_year_raw)
        else:
            start_year = today.year
            if _date(start_year, start_month, start_day) < today:
                start_year += 1
        end_year_raw = pairs[-1][0]
        end_year = int(end_year_raw) if end_year_raw else start_year
        end_month, end_day = int(pairs[-1][1]), int(pairs[-1][2])
        start = _date(start_year, start_month, start_day)
        end = _date(end_year, end_month, end_day)
    except (ValueError, OverflowError):
        return None
    if end < start:
        return None
    return start.isoformat(), end.isoformat()


def _hmin_of(time_text: str) -> int:
    """HH:MM → 当日分钟数（模型层已锁格式；防御性回落 0）。"""
    try:
        hour, minute = time_text.split(":", 1)
        return int(hour) * 60 + int(minute)
    except (TypeError, ValueError):
        return 0


def _fmt_hmin(minutes: int) -> str:
    """当日分钟数 → HH:MM（钳 [0, 1439]）。"""
    clamped = max(0, min(int(minutes), 23 * 60 + 59))
    return f"{clamped // 60:02d}:{clamped % 60:02d}"


def _slot_period_of(hour: int) -> str:
    """时段标签按时刻推导（P3-b：13:25=afternoon 而非按 slot 序号错标 evening）。"""
    if hour < 5:
        return "night"
    if hour < 12:
        return "morning"
    if hour < 18:
        return "afternoon"
    if hour < 22:
        return "evening"
    return "night"


def _brief_field(brief: Mapping[str, Any], key: str) -> tuple[str, str]:
    """brief.fields.<key> → (value, source)（缺项空串；畸形防御不抛）。"""
    fields = brief.get("fields")
    entry = fields.get(key) if isinstance(fields, Mapping) else None
    if isinstance(entry, Mapping):
        return str(entry.get("value") or ""), str(entry.get("source") or "")
    if entry is None:
        return "", ""
    return str(entry), ""


def _resolve_pace(brief: Mapping[str, Any]) -> Pace:
    """brief.pace 值面 → TripPlan.pace 三值（未命中/缺席回落 standard）。"""
    value, _source = _brief_field(brief, "pace")
    return _PACE_ALIASES.get(value.strip().lower(), "standard")


def _safe_expert_models(
    model_cls: type[Any],
    raw_items: Any,
    domain: str,
    errors: list[dict[str, Any]],
) -> list[Any]:
    """域卡模型校验防御臂（F5）：单卡畸形跳过 + errors 留痕 card_invalid（不炸节点）。"""
    if not isinstance(raw_items, list):
        return []
    models: list[Any] = []
    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        try:
            models.append(model_cls.model_validate(dict(item)))
        except ValidationError as exc:
            errors.append(
                {
                    "stage": "orchestrate",
                    "reason": "card_invalid",
                    "domain": domain,
                    "error": type(exc).__name__,
                }
            )
    return models


def _amount_tokens(text: str) -> list[tuple[float, str | None]]:
    """文本 → (数值, 单位) 序列（先剥千分位逗号；单位欠省记 None——报价面缺省=元）。"""
    cleaned = text.replace(",", "")
    tokens: list[tuple[float, str | None]] = []
    for number, unit in _AMOUNT_TOKEN_RE.findall(cleaned):
        try:
            tokens.append((float(number), unit or None))
        except ValueError:
            continue
    return tokens


def _parse_price_upper(price: PriceInfo) -> float | None:
    """PriceInfo.range → 报价区间上界（保守口径；无数字=N/A 返回 None，不造金额）。

    P2-5 评审修复：先剥千分位逗号（「1,200」=1200 非 200），识别 万/k 量级单位
    （与预算单位换算共用 ``_AMOUNT_UNITS``/``_amount_tokens``——零两实现漂移）。
    """
    tokens = _amount_tokens(str(price.range))
    if not tokens:
        return None
    return max(value * _AMOUNT_UNITS.get(unit or "", 1.0) for value, unit in tokens)


def _parse_budget_amount(raw: str) -> float | None:
    """brief 预算值面 → CNY 元金额（P1 评审修复：按单位换算，无单位/不可解析→None）。

    单位集与 intake L0 budget 正则同源（万×10000 / k×1000 / 元·块×1）；无单位
    （裸数字）或非金额文本不评估（不猜币种量级——反编造）。
    """
    for value, unit in _amount_tokens(raw):
        if unit is None or unit not in _AMOUNT_UNITS:
            continue
        amount = value * _AMOUNT_UNITS[unit]
        return amount if amount > 0 else None
    return None


def _build_budget(
    *,
    transport: list[TransportCard],
    hotels: list[HotelCard],
    attractions: list[AttractionCard],
    dining: list[DiningCard],
    specialties: list[SpecialtyCard],
    brief: Mapping[str, Any],
    assumptions: list[str],
) -> Budget:
    """预算块确定性装配（B4-07）：各卡报价上界按 (类别,币种,source,date) 分组 Σ；
    statedBudget 溯源对来自 intake brief 预算字段；overage 相对 brief 预算值求。"""
    card_groups: tuple[tuple[str, list[Any]], ...] = (
        ("交通", list(transport)),
        ("住宿", list(hotels)),
        ("景点", list(attractions)),
        ("餐饮", list(dining)),
        ("特产", list(specialties)),
    )
    buckets: dict[tuple[str, str, str, str], float] = {}
    ordered_keys: list[tuple[str, str, str, str]] = []
    for label, cards in card_groups:
        for card in cards:
            price = getattr(card, "price", None)
            if not isinstance(price, PriceInfo):
                continue
            amount = _parse_price_upper(price)
            if amount is None:
                continue
            key = (label, price.currency, price.source, price.date)
            if key not in buckets:
                buckets[key] = 0.0
                ordered_keys.append(key)
            buckets[key] += amount
    categories = [
        BudgetItem(
            category=key[0],
            amount=buckets[key],
            currency=key[1],
            provenance=Provenance(source=key[2], date=key[3]),
        )
        for key in ordered_keys
    ]
    total = sum(
        item.amount for item in categories if item.currency == _STATED_BUDGET_CURRENCY
    )
    foreign_currencies = sorted(
        {item.currency for item in categories if item.currency != _STATED_BUDGET_CURRENCY}
    )
    budget_value, budget_source = _brief_field(brief, "budget")
    stated_amount = _parse_budget_amount(budget_value) if budget_value else None
    stated_budget: Provenance | None = None
    overage = 0.0
    if stated_amount is None:
        assumptions.append(
            "用户预算未在 brief 中明示或不可解析（缺单位/非金额）——"
            "budget.overagePercent 不评估（保持 0.0）"
        )
    else:
        stated_budget = Provenance(
            source="intake_brief" + (f":{budget_source}" if budget_source else ""),
            date=_date.today().isoformat(),
        )
        if total > 0:
            overage = min(10.0, max(0.0, round((total - stated_amount) / stated_amount, 4)))
    if foreign_currencies:
        assumptions.append(
            "存在异币种报价（"
            + "、".join(foreign_currencies)
            + "）——异币种报价未计入 stated 预算对比（仅按 CNY 求和）"
        )
    if categories:
        assumptions.append("预算分类金额=各域卡报价区间上界求和（保守口径，未乘晚数/人数）")
    return Budget(
        categories=categories,
        stated_budget=stated_budget,
        overage_percent=overage,
    )


def _build_days(
    *,
    dates: tuple[str, str],
    transport: list[TransportCard],
    attractions: list[AttractionCard],
    dining: list[DiningCard],
    specialties: list[SpecialtyCard],
    pace: Pace,
    assumptions: list[str],
) -> list[DayPlan]:
    """逐日行程确定性装配（B4-07，零 LLM）。

    - start..end 逐日（含端点）；transport outbound/return 锚点定首尾日
      archetype=arrival/departure，其余 city；
    - attraction 卡按 visit_date 落对应日 slots（缺日期/日期越界/到达日晚间 →
      按卡序确定性排入有余量日：容量=pace 密度上限，全满则不硬塞并 assumptions
      分类注明——越界与缺日期分开计数）；
    - 每日恰一主锚 leadAnchor=当日首个 slot（来自 attraction 卡）；无 slot 日保持
      空串诚实缺席（交由冲突引擎 r3 检出）；
    - dining/specialty（无日期字段）按卡序轮转对位 day.dining / day.specialties；
    - slot 时刻/时长为骨架排程假设：到达日首 slot 按 recommendedArrival+transfer
      后移（超过 22:00 则该日不排 slot，避免人为制造 r1 冲突）；返程日按
      hardCutoff−buffer−duration 倒推末 slot、其余向前排（避免人为制造 r2 冲突）；
    - period 按 slot 时刻推导（_slot_period_of），不按序号。
    """
    start_d = _date.fromisoformat(dates[0])
    end_d = _date.fromisoformat(dates[1])
    day_dates: list[_date] = []
    cursor = start_d
    while cursor <= end_d:
        day_dates.append(cursor)
        cursor += timedelta(days=1)
    date_texts = [day.isoformat() for day in day_dates]
    first_date, last_date = date_texts[0], date_texts[-1]
    outbound_dates = {card.date for card in transport if card.leg == "outbound"}
    return_dates = {card.date for card in transport if card.leg == "return"}

    archetypes: list[Archetype] = []
    for date_text in date_texts:
        archetype: Archetype = "city"
        if date_text == first_date and date_text in outbound_dates:
            archetype = "arrival"
        elif date_text == last_date and date_text in return_dates:
            archetype = "departure"
        archetypes.append(archetype)

    # 逐日时刻锚（到达日后移；返程日倒推末 slot；到达过晚不排 slot）
    base_mins: list[int] = []
    skipped_days: set[int] = set()
    latest_start_mins: dict[int, int] = {}
    for idx, date_text in enumerate(date_texts):
        base_min = _SLOT_BASE_START_MIN
        if archetypes[idx] == "arrival":
            anchor = next(
                (
                    t
                    for t in transport
                    if t.leg == "outbound"
                    and t.date == date_text
                    and t.recommended_arrival is not None
                ),
                None,
            )
            if anchor is not None and anchor.recommended_arrival is not None:
                base_min = max(
                    base_min, _hmin_of(anchor.recommended_arrival) + _TRANSFER_BUFFER_MIN
                )
            if base_min > _SLOT_LAST_MIN:
                skipped_days.add(idx)
        elif archetypes[idx] == "departure":
            cutoffs = [
                _hmin_of(t.hard_cutoff)
                for t in transport
                if t.leg == "return"
                and t.date == date_text
                and t.hard_cutoff is not None
            ]
            if cutoffs:
                latest_start_mins[idx] = (
                    max(cutoffs) - _TRANSFER_BUFFER_MIN - _SLOT_DURATION_MIN
                )
        base_mins.append(base_min)

    slot_limit = _PACE_SLOT_LIMITS.get(pace, 4)
    assigned: list[list[AttractionCard]] = [[] for _ in date_texts]
    date_to_index = {text: idx for idx, text in enumerate(date_texts)}
    requeued: list[tuple[AttractionCard, str]] = []
    for card in attractions:
        if card.visit_date is None:
            requeued.append((card, "missing_date"))
        elif card.visit_date not in date_to_index:
            requeued.append((card, "out_of_range"))
        elif date_to_index[card.visit_date] in skipped_days:
            requeued.append((card, "late_arrival"))
        else:
            assigned[date_to_index[card.visit_date]].append(card)
    unscheduled_count = 0
    rotation = 0
    placed_counts: dict[str, int] = {
        "missing_date": 0,
        "out_of_range": 0,
        "late_arrival": 0,
    }
    for card, reason in requeued:
        placed = False
        for offset in range(len(assigned)):
            idx = (rotation + offset) % len(assigned)
            if idx in skipped_days:
                continue
            if len(assigned[idx]) < slot_limit:
                assigned[idx].append(card)
                placed_counts[reason] += 1
                rotation = (idx + 1) % len(assigned)
                placed = True
                break
        if not placed:
            unscheduled_count += 1
    if placed_counts["missing_date"]:
        assumptions.append(
            f"{placed_counts['missing_date']} 个景点卡缺到访日期——按卡序确定性排入逐日行程（假设）"
        )
    if placed_counts["out_of_range"]:
        assumptions.append(
            f"{placed_counts['out_of_range']} 个景点卡到访日期越界，已重排逐日行程（假设）"
        )
    if placed_counts["late_arrival"]:
        assumptions.append(
            f"{placed_counts['late_arrival']} 个景点卡原定到达日（进城过晚不排 slot），"
            "已重排逐日行程（假设）"
        )
    if skipped_days:
        assumptions.append(
            "到达日进城可用时刻晚于 22:00——该日不排景点 slot（leadAnchor 诚实缺席，"
            "交冲突引擎 r3 检出）"
        )
    if unscheduled_count:
        assumptions.append(
            f"{unscheduled_count} 个景点卡超出 pace 密度上限未排入逐日行程（可调节奏后重排）"
        )

    dining_names = [card.name for card in dining]
    specialty_names = [card.name for card in specialties]
    if dining_names or specialty_names:
        assumptions.append("餐饮/特产卡无日期字段——按卡序轮转对位逐日行程（假设）")

    days: list[DayPlan] = []
    day_count = len(date_texts)
    for idx, date_text in enumerate(date_texts):
        archetype = archetypes[idx]
        # 同名去重（重复卡不得破坏「每日恰一主锚」）
        seen_names: set[str] = set()
        unique_cards: list[AttractionCard] = []
        for card in assigned[idx]:
            if card.name in seen_names:
                continue
            seen_names.add(card.name)
            unique_cards.append(card)
        slots: list[Slot] = []
        if idx not in skipped_days and unique_cards:
            base_min = base_mins[idx]
            if archetype == "departure" and idx in latest_start_mins:
                # 返程日按 hard_cutoff 倒推末 slot（末 slot 结束+行李 buffer ≤ cutoff），
                # 其余向前排；步距不足以铺满窗口时压缩步距（不越 09:00 起点）
                latest_start = min(
                    _SLOT_LAST_MIN, max(base_min, latest_start_mins[idx])
                )
                count = len(unique_cards)
                if count == 1:
                    slot_starts = [latest_start]
                else:
                    available = latest_start - base_min
                    step = min(_SLOT_STEP_MIN, max(0, available // (count - 1)))
                    slot_starts = [
                        max(base_min, latest_start - (count - 1 - pos) * step)
                        for pos in range(count)
                    ]
            else:
                slot_starts = [
                    min(base_min + pos * _SLOT_STEP_MIN, _SLOT_LAST_MIN)
                    for pos in range(len(unique_cards))
                ]
            for card, start_min in zip(unique_cards, slot_starts):
                slot_time = _fmt_hmin(start_min)
                slots.append(
                    Slot(
                        period=_slot_period_of(_hmin_of(slot_time) // 60),
                        name=card.name,
                        time=slot_time,
                        coord=card.coord,
                        buffer_min=_SLOT_BUFFER_MIN,
                        duration_min=_SLOT_DURATION_MIN,
                    )
                )
        days.append(
            DayPlan(
                date=date_text,
                weekday=_WEEKDAY_NAMES[day_dates[idx].weekday()],
                archetype=archetype,
                lead_anchor=slots[0].name if slots else "",
                slots=slots,
                attractions=[card.name for card in unique_cards],
                dining=[name for pos, name in enumerate(dining_names) if pos % day_count == idx],
                specialties=[
                    name for pos, name in enumerate(specialty_names) if pos % day_count == idx
                ],
            )
        )
    return days


def partition_injected_cards(
    injected: Any,
) -> tuple[set[str], list[str]]:
    """OQ-16 读侧注入分区（travel 批次 5 钉定书 §三 A4——resume 只重派缺失域）。

    入参=state 键 ``travel_domain_cards``（list 形态，条目带 domain 键——K9 双形状
    纪律：DB 列=按域 map、state 键=list，TurnRunner 读侧已 map→list 转换注入）。
    返回 ``(done_domains, todo_roles)``：done=status="ok" 且 card 为 Mapping 的在档
    域（零重派）；todo=按 TRAVEL_ROLES 序的缺失域（重派）。畸形条目（无 domain/
    非 ok）一律归 todo——失败域重派语义。"""
    if not isinstance(injected, list):
        return set(), list(TRAVEL_ROLES)
    done: set[str] = set()
    for entry in injected:
        if not isinstance(entry, Mapping):
            continue
        domain = str(entry.get("domain") or "")
        if domain in TRAVEL_ROLES and entry.get("status") == "ok" and isinstance(
            entry.get("card"), Mapping
        ):
            done.add(domain)
    todo = [role for role in TRAVEL_ROLES if role not in done]
    return done, todo


def _build_orchestrator_agent(
    *,
    model: Any,
    subagents: list[dict[str, Any]],
    system_prompt: str,
) -> Any:
    """统筹 agent 编译（§四装配形态单一事实源——FS 收窄护栏内省缝）。"""
    return create_deep_agent(
        model=model,
        tools=[],  # task（SubAgentMiddleware 自带）+ read_file（FS 收窄原地替换 8→1）
        subagents=cast("list[SubAgent]", subagents),
        system_prompt=system_prompt,
        middleware=[
            FilesystemMiddleware(
                backend=StateBackend(),
                tools=["read_file"],  # 原地替换：只读 FS，read_file 必留（驱逐回读通道）
            )
        ],
    )


async def travel_orchestrate(state: Any, config: RunnableConfig | None = None) -> dict[str, Any]:
    """travel_orchestrate 节点（真件；关闸/无执行面=批次 2 直通退化——G3）。"""
    section = _travel_section(state)
    enabled = section.get("enabled") is True
    configurable = (config or {}).get("configurable") or {}
    has_surface = isinstance(configurable.get("search_chain"), SearchChain)
    if not enabled or not has_surface:
        return _stub_orchestrate()
    return await _real_orchestrate(state, config, section, configurable)


def _stub_orchestrate() -> dict[str, Any]:
    """批次 2 直通退化形态（graphs/travel.py 桩逐字节迁移——G3 零外部行为差异）。"""
    entries = [{"subtopic": domain, "status": "running"} for domain in TRAVEL_ROLES]
    emit_stage("orchestrate", "running", extra={"subagents": [dict(entry) for entry in entries]})
    for done_count in range(1, len(TRAVEL_ROLES) + 1):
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
            for domain in TRAVEL_ROLES
        ],
        "travel_plan": {},
        "travel_conflict_round": 0,
    }


async def _real_orchestrate(
    state: Any,
    config: RunnableConfig | None,
    section: dict[str, Any],
    configurable: Mapping[str, Any],
) -> dict[str, Any]:
    """真件路：四实例装配 → create_deep_agent 派发 → gate 收卡 → TripPlan 汇总。

    B4-13 评审修复：装配段（模型构建/工具装配/子专家编译/统筹 agent 编译）纳入
    异常包络——装配失败 errors 留痕 orchestrator_failed + 四域占位卡降级收口（与
    「降级不空票」自订纪律一致），不再穿出使整轮 failed；取消信号仍穿透。
    """
    spec_snapshot = state.get("spec") if isinstance(state, Mapping) else {}
    turn_id = str(state.get("turn_id") or "") or None
    brief = state.get("travel_brief") if isinstance(state, Mapping) else None
    brief = brief if isinstance(brief, Mapping) else {}
    brief_block = _brief_block(brief)
    errors: list[dict[str, Any]] = []

    # OQ-16 读侧注入分区（批次 5 钉定书 §三 A4）：travel_domain_cards（list 形态）
    # 中在档 ok 域零重派、缺失域重派——D1 组合判据的 node 侧承载（注入启停判据
    # =TurnRunner 读侧：failed 轮 regenerate 注入、completed/degraded 全量重跑不注入）。
    injected_cards = (
        state.get("travel_domain_cards") if isinstance(state, Mapping) else None
    )
    done_domains, todo_roles = partition_injected_cards(injected_cards)
    injected_by_domain: dict[str, dict[str, Any]] = {}
    if isinstance(injected_cards, list):
        for entry in injected_cards:
            if isinstance(entry, Mapping) and str(entry.get("domain") or "") in done_domains:
                injected_by_domain[str(entry.get("domain"))] = dict(entry)

    # B4-03 评审修复（§7.1 供料链单实例）：TurnRunner 轮级注入（configurable
    # travel_tool_recorder）时共享该实例——四专家 Observation middleware 与
    # travel_writer 聚合同一份 tools_summary_compact；注入缺席（单测直调）回落自建。
    recorder = configurable.get(TOOL_RECORDER_CONFIG_KEY)
    recorder = recorder if isinstance(recorder, ToolCallRecorder) else ToolCallRecorder()
    progress: dict[str, str] = {
        role: ("done" if role in done_domains else "running") for role in TRAVEL_ROLES
    }

    def _progress_frame() -> None:
        emit_stage(
            "orchestrate",
            "running",
            extra={"subagents": [{"subtopic": role, "status": status} for role, status in progress.items()]},
        )

    def _status_cb(role: str, status: str) -> None:
        progress[role] = status
        _progress_frame()

    emit_stage(
        "orchestrate",
        "running",
        extra={"subagents": [dict(entry) for entry in (
            [{"subtopic": role, "status": progress[role]} for role in TRAVEL_ROLES]
        )]},
    )

    gates: list[TravelExpertGate] = []
    agent: Any | None = None
    agent_config: dict[str, Any] = {}
    dispatch: HumanMessage | None = None
    try:
        alias = resolve_chat_alias(state if isinstance(state, Mapping) else {}, config)
        main_model = build_chat_model(alias)
        subagents: list[dict[str, Any]] = []
        for role in todo_roles:
            toolset = await build_travel_tools(
                role,
                spec=spec_snapshot if isinstance(spec_snapshot, Mapping) else {},
                registry=configurable.get("tools_registry"),
                search_chain=configurable.get("search_chain"),
                read_chain=configurable.get("read_chain"),
                mcp_snapshot=configurable.get("mcp_snapshot"),
                deadline=configurable.get("turn_deadline"),
            )
            expert_model = build_chat_model(alias)
            middleware = assemble_expert_middleware(
                section,
                role=role,
                model=expert_model,
                recorder=recorder,
                prompt_variables={"brief_block": brief_block},
            )
            prompt_text = render_prompt(
                resolve_prompt(f"travel.expert.{role}"),
                {"brief_block": brief_block},
            )
            spec_dict = travel_expert_spec(
                role,
                model=expert_model,
                toolset=toolset,
                middleware=middleware,
                prompt_text=prompt_text,
            )
            compiled = create_sub_agent(spec_dict)
            gate = TravelExpertGate(
                role,
                compiled,
                travel_spec=section,
                turn_id=turn_id,
                status_cb=_status_cb,
            )
            gates.append(gate)
            subagents.append(
                {
                    "name": f"travel-{role}",
                    "description": EXPERT_DESCRIPTIONS[role],
                    "runnable": gate.runnable(),
                }
            )

        domains_block = "\n".join(
            f"- travel-{role}: {EXPERT_DESCRIPTIONS[role]}" for role in todo_roles
        )
        orchestrator_prompt = render_prompt(
            resolve_prompt("travel.expert.orchestrator"),
            {"brief_block": brief_block, "domains_block": domains_block},
        )
        agent = _build_orchestrator_agent(
            model=main_model,
            subagents=subagents,
            system_prompt=orchestrator_prompt,
        )
        agent_config = {**(dict(config) if config else {})}  # type: ignore[typed-dict-item]
        agent_config["recursion_limit"] = _recursion_limit(section)
        # OQ-16：只派缺失域（在档域零重派）；todo 全空 → 跳过统筹主循环（零派发，
        # 注入域卡直接进汇总装配）
        dispatch = (
            HumanMessage(
                "请依次派发以上"
                f"{len(todo_roles)}"
                "个域的研究任务（task 工具，subagent_type=travel-<域>），"
                "全部回传后直接收尾汇总，不再追加研究。"
            )
            if todo_roles
            else None
        )
    except (TurnCanceledSignal, asyncio.CancelledError):
        raise  # 取消非故障：穿透（TurnRunner 取消收尾面直达）
    except Exception as exc:  # noqa: BLE001 —— 装配失败非终止：占位降级收口（B4-13）
        errors.append(
            {"stage": "orchestrate", "reason": "orchestrator_failed", "error": type(exc).__name__}
        )
        AgentLog(
            message=(
                "travel 统筹装配失败（占位降级收口）："
                f"{type(exc).__name__}: "
                f"{sanitize_log_text(redact_secret_query(str(exc)), limit=200)}"
            ),
            graph="travel",
            node="orchestrate",
        ).warning()
        agent = None

    dispatch_attempted = agent is not None
    if agent is not None and dispatch is not None:
        try:
            # 评估声明键（钉定书 §7.1：orchestrate=plan 面——eval_plan=True，eval_mode
            # 缺省取 state["mode"]="travel"；deep_planner.py:282 同款 target="plan"
            # 形态；AST 哨兵 wired 面——test_agent_observability）
            await agent.ainvoke(
                {"messages": [dispatch]},
                config=with_eval_metadata(cast(RunnableConfig, agent_config), state, target="plan"),
            )
        except (TurnCanceledSignal, asyncio.CancelledError):
            raise  # 取消非故障：穿透（TurnRunner 取消收尾面直达）
        except Exception as exc:  # noqa: BLE001 —— 主循环失败非终止：已收卡保留（deep 先例）
            errors.append(
                {"stage": "orchestrate", "reason": "orchestrator_failed", "error": type(exc).__name__}
            )
            AgentLog(
                message=(
                    "travel 统筹主循环失败（已收卡保留）："
                    f"{type(exc).__name__}: "
                    f"{sanitize_log_text(redact_secret_query(str(exc)), limit=200)}"
                ),
                graph="travel",
                node="orchestrate",
            ).warning()

    gates_by_role = {gate.role: gate for gate in gates}
    outcomes: list[dict[str, Any]] = []
    for role in TRAVEL_ROLES:
        if role in done_domains:
            # OQ-16：在档域卡零重派——注入条目原样进汇总（读侧 map→list 转换后形态，
            # 条目带 domain 键）
            outcomes.append(dict(injected_by_domain[role]))
            continue
        gate = gates_by_role.get(role)
        outcome = gate.outcome if gate is not None else None
        if outcome is None:
            outcome = {"domain": role, "status": "unverified", "failed": True}
            if gate is not None and dispatch_attempted:
                errors.append(
                    {"stage": "orchestrate", "reason": "domain_not_dispatched", "domain": role}
                )
        outcomes.append(outcome)
        if gate is not None:
            errors.extend(gate.errors)
    emit_stage("orchestrate", "done")

    try:
        plan_dump, plan_errors = _assemble_plan(
            outcomes,
            brief,
            str(state.get("query") or "") if isinstance(state, Mapping) else "",
        )
    except (TurnCanceledSignal, asyncio.CancelledError):
        raise  # 取消非故障：穿透（TurnRunner 取消收尾面直达）
    except Exception as exc:  # noqa: BLE001 —— 装配异常非终止：plan_deferred 留痕
        plan_dump, plan_errors = None, []
        errors.append(
            {"stage": "orchestrate", "reason": "plan_deferred", "error": type(exc).__name__}
        )
        AgentLog(
            message=(
                "travel 行程装配失败（TripPlan 诚实缺席）："
                f"{type(exc).__name__}: "
                f"{sanitize_log_text(redact_secret_query(str(exc)), limit=200)}"
            ),
            graph="travel",
            node="orchestrate",
        ).warning()
    errors.extend(plan_errors)
    return {
        "travel_domain_cards": outcomes,
        "travel_plan": plan_dump if plan_dump is not None else {},
        "travel_conflict_round": 0,
        "errors": errors,
    }


def _assemble_plan(
    outcomes: list[dict[str, Any]],
    brief: Mapping[str, Any],
    query: str,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """四域收卡 → TripPlan.model_dump（snake；反编造铁律——不可定即缺席不编造）。

    - 目的地名=brief.fields.destination.value；起止日=brief.fields.travel_dates 值面
      ISO 日期（需 ≥2 枚）；bbox=已收卡坐标（hotel/attraction coord）包络——
      三者任一不可定 → (None, [plan_deferred 留痕])，conflict 引擎走 plan_missing
      降级路径（零编造坐标/日期）；
    - 空域=占位标注进 disclosures（§四）；
    - **B4-07 确定性装配（零 LLM）**：days[]=逐日骨架（transport 到达/返程锚点定
      首尾日 archetype=arrival/departure；attraction 按 visit_date 落 slot、每日恰一
      主锚；dining/specialty 无日期轮转对位；pace 作密度参考）；budget.categories=
      各卡报价上界按 (类别,币种,source,date) 分组 Σ；statedBudget 溯源对来自 intake
      brief 预算字段；overage 相对 brief 预算值计算——数据不足字段诚实缺席
      （assumptions 注记，不编造）；
    - **F5 防御臂**：单卡模型校验失败跳过该卡 + errors 留痕 card_invalid（不炸节点）。
    """
    errors: list[dict[str, Any]] = []
    raw_items: dict[str, list[Any]] = {
        "transport": [],
        "hotel": [],
        "attraction": [],
        "dining": [],
        "specialty": [],
    }
    disclosures: list[str] = []

    for outcome in outcomes:
        domain = str(outcome.get("domain") or "")
        if outcome.get("status") != "ok":
            disclosures.append(_disclosure_line(outcome))
            continue
        card = outcome.get("card")
        if not isinstance(card, Mapping):
            continue
        if domain == "transport":
            items = card.get("transport")
            if isinstance(items, list):
                raw_items["transport"].extend(items)
        elif domain == "hotel":
            items = card.get("hotels")
            if isinstance(items, list):
                raw_items["hotel"].extend(items)
        elif domain == "attraction":
            items = card.get("attractions")
            if isinstance(items, list):
                raw_items["attraction"].extend(items)
        elif domain == "dining":
            items = card.get("dining")
            if isinstance(items, list):
                raw_items["dining"].extend(items)
            items = card.get("specialties")
            if isinstance(items, list):
                raw_items["specialty"].extend(items)

    transport_cards: list[TransportCard] = _safe_expert_models(
        TransportCard, raw_items["transport"], "transport", errors
    )
    hotels: list[HotelCard] = _safe_expert_models(HotelCard, raw_items["hotel"], "hotel", errors)
    attractions: list[AttractionCard] = _safe_expert_models(
        AttractionCard, raw_items["attraction"], "attraction", errors
    )
    dining: list[DiningCard] = _safe_expert_models(
        DiningCard, raw_items["dining"], "dining", errors
    )
    specialties: list[SpecialtyCard] = _safe_expert_models(
        SpecialtyCard, raw_items["specialty"], "specialty", errors
    )
    coords: list[GeoPoint] = [card.coord for card in hotels] + [
        card.coord for card in attractions
    ]

    destination_name, _destination_source = _brief_field(brief, "destination")
    dates_value, _dates_source = _brief_field(brief, "travel_dates")
    dates = _resolve_dates(dates_value)
    if dates is not None:
        try:
            start_check = _date.fromisoformat(dates[0])
            end_check = _date.fromisoformat(dates[1])
        except ValueError:
            dates = None
        else:
            if end_check < start_check:
                dates = None
    used_cn_year = (
        dates is not None
        and not _ISO_DATE_RE.search(dates_value)
        and not _CN_EXPLICIT_YEAR_RE.search(dates_value)
    )

    if (
        not destination_name
        or dates is None
        or not coords
        or not (transport_cards or hotels or attractions or dining)
    ):
        errors.append(
            {
                "stage": "orchestrate",
                "reason": "plan_deferred",
                "detail": "目的地/ISO 日期/坐标包络不可定——TripPlan 诚实缺席（反编造）",
            }
        )
        return None, errors

    lons = [coord.lng for coord in coords]
    lats = [coord.lat for coord in coords]
    pace = _resolve_pace(brief)
    assumptions = [
        "逐日行程（days）=四域卡按日期信息确定性推导（零 LLM；slot 时刻/时长为骨架排程假设）",
        "坐标包络=已收卡坐标确定性推导（GCJ-02，零编造）",
    ]
    if used_cn_year and dates is not None:
        assumptions.append(
            "出行年份未在 query 明示——按最近可达成行档期取 " + dates[0][:4] + " 年（intake 中文日期语义）"
        )
    days = _build_days(
        dates=dates,
        transport=transport_cards,
        attractions=attractions,
        dining=dining,
        specialties=specialties,
        pace=pace,
        assumptions=assumptions,
    )
    budget = _build_budget(
        transport=transport_cards,
        hotels=hotels,
        attractions=attractions,
        dining=dining,
        specialties=specialties,
        brief=brief,
        assumptions=assumptions,
    )
    plan = TripPlan(
        title=f"{destination_name} 行程规划",
        start_date=dates[0],
        end_date=dates[1],
        destination=Destination(
            name=destination_name,
            bbox=BBox(sw=GeoPoint(lng=min(lons), lat=min(lats)), ne=GeoPoint(lng=max(lons), lat=max(lats))),
        ),
        pace=pace,
        transport=transport_cards,
        hotels=hotels,
        attractions=attractions,
        dining=dining,
        specialties=specialties,
        days=days,
        budget=budget,
        assumptions=assumptions,
        disclosures=disclosures,
        disclaimer=(
            "本行程由四域检索卡确定性汇总生成（逐日排程为骨架推导——slot 时刻/分配为"
            "规划假设，非外部实测事实）。"
        ),
    )
    return plan.model_dump(), errors
