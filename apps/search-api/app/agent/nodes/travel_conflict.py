"""conflict_check 零 LLM 确定性规则引擎 + conflict_resolve 自动修复回路
（travel 批次 4——钉定书 §五落地；REQ-079/M8/ADR-026）。

契约溯源（冻结面，不改语义）：
- 钉定书 `docs/research/travel-b4-interface-sheet-20261231.md` §五：11 条规则注册表
  （立项 §3.4 表序 1:1；r10=天气联动、r11=婴幼午休批内定稿）——9 hard + 2 soft；
  soft 两规则运行态读 Nacos `travel.conflict.*` 开关（``weather_rule_enabled`` /
  ``child_rest_enabled``——validator StrictBool 已在位，缺省 false 灰度），产出建议
  **不进 trip_approval 触发条件**（批次 1 决定书【七】）；
- ConflictFinding{rule_id, severity, entities, suggestion, fixable} → state 键
  ``travel_conflicts``；**hard 冲突批次 4 行为=不挂起**（§5.4/§八.7）：conflicts[]
  载荷留存待批次 5 挂门，route 恒出 writer、不置 degraded；
- conflict_resolve 修复动作=按 rule_id 的确定性函数 map（零 LLM，§5.2）：删减超
  密度 slot（r3）/ 启用 backups[] 预置替补（r5/r7/r8/r9 实体级）/ buffer 拉长
  （r4）/ 换备选酒店（r7）/ 时段后移（r1）/ 时段前移（r2）/ 移除未验证项→转
  搜索建议卡（r5/r8）；复检=回 conflict_check 全量重跑（非增量）；轮次计数=state
  键 ``travel_conflict_round``（初始 0，conflict_check 入口 +1）；route 判据=
  round < ``CONFLICT_LOOP_MAX``(=3，graphs/travel.py:53 既有常量同值——nodes→
  graphs 反向 import 会成环，本模块钉同值、接线批消费本常量) ∧ 存在 fixable 未解
  hard 冲突 → 回回路；否则进 writer；
- 规则 4 高德真实耗时（§5.3 纠正口径）：经 **族装载位** ``registry.acquire_tool_
  family("amap")``（``TRAVEL_MCP_SOURCES={'fliggy'}`` 单工具白名单拒绝非 fliggy 源
  ——acquire_travel_tool 口径不可用）→ ``AmapChannel(family, timeout_s, breaker,
  clock)``（计账唯一收口 call_raw）按相邻 slot 对距离选径（驾车/公交/步行）取真实
  耗时；**独立 ToolCallBudget 实例**（不占专家 budget——spec.travel.tool_limits
  语义=每工具每专家轮内计数；conflict 引擎复用 amap_route=30 同值形态为内置常量
  ``CONFLICT_AMAP_ROUTE_LIMIT``，键面零新增）；注入缝=``route_time_resolver`` 构造
  参数（单测 mock 零网络；生产缺省=``default_route_time_resolver`` AmapChannel
  适配器）；G3/降级：mcp.json amap ``enabled=false`` / 装载缺席 / 熔断开路 → r4
  整条**降级跳过**（findings 附 ``data_tier=unverified`` 说明性条目——soft、
  fixable=False，不产 hard 冲突不阻塞；errors 留痕
  ``{"stage":"conflict","reason":"amap_unavailable"}``——观测面可见「规则因源缺席
  未跑」而非「零冲突」假象，钉定书 §十.6）。

机械断言承载（立项 §3.3 钉字——不进 Pydantic 校验器）：双腿齐（r1/r2 消费）、
每日恰一主锚（r3）、坐标 ∈ bbox（r5）。

state 键注：``travel_plan``/``travel_conflict_round`` 的 TravelState 声明面归统筹
路（钉定书 §九 C 路独占 state.py）——本模块经 ``dict(state)`` 快照防御读取（键缺
席=零值），声明落位后语义不变。

实体引用编码（entities list[str] 的确定性 token 面，check/fix 两端共同消费）：
``day:<date>`` / ``slot:<idx>:<name>`` / ``hotel:<name>`` / ``anchor`` /
``limit:<n>`` / ``need_min:<n>`` / ``gap_min:<n>`` / ``start_at:<HH:MM>`` /
``cutoff:<HH:MM>`` / ``luggage_min:<n>`` / ``reason:<tag>`` / ``data_tier=unverified``
"""

import asyncio
import math
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from langchain_core.runnables import RunnableConfig
from pydantic import ValidationError

from app.agent.graphs.signals import emit_stage
from app.agent.tools.registry import CircuitBreaker
from app.agent.tools.travel.amap import AMAP_ROUTE_IMPLEMENTED_MODES, AmapChannel
from app.agent.tools.travel.guards import ToolCallBudget, TravelBudgetExhaustedError
from app.config_center.validator import TravelConflictSpec
from app.db.models.approval import TRIP_GATE_KIND, TRIP_GATE_PAYLOAD_SCHEMA_VERSION
from app.schemas.trip import (
    BBox,
    DayPlan,
    GeoPoint,
    Slot,
    TripPlan,
)

__all__ = [
    "CONFLICT_AMAP_ROUTE_LIMIT",
    "CONFLICT_LOOP_MAX",
    "ConflictFinding",
    "ConflictRule",
    "RULE_REGISTRY",
    "assemble_trip_gate_payload",
    "conflict_check",
    "conflict_check_node",
    "conflict_resolve",
    "default_route_time_resolver",
    "route_after_conflict",
    "trip_gate_verdict_of",
]

# ── 代码常量（与环境无关的纯逻辑值——配置三分法归代码层）──

#: conflict_resolve 复检回路帽（graphs/travel.py:53 既有常量同值；钉定书 §5.2——
#: nodes→graphs 反向 import 会成环，本模块钉同值、接线批以本常量为准）
CONFLICT_LOOP_MAX: Final[int] = 3

#: 规则 4 独立预算：spec.travel.tool_limits.amap_route 同值内置常量（键面零新增、
#: 注释登记——钉定书 §5.3；独立实例不占四专家 budget）
CONFLICT_AMAP_ROUTE_LIMIT: Final[int] = 30

#: 密度三档内置缺省（nacos-config §3 travel.conflict.density_limits 提案值同源；
#: spec 键缺失/缺档回落）
DEFAULT_DENSITY_LIMITS: Final[dict[str, int]] = {"leisurely": 3, "standard": 4, "compact": 5}

#: 规则 6 预算超支硬阈（立项 §3.4 表值 15%——代码常量，如需热更走契约增量批）
OVERAGE_HARD_THRESHOLD: Final[float] = 0.15

#: 日有效时长上限（22:00——规则 4b「日有效时长 ≥ Σ(slot+buffer)」判定窗口右界）
_DAY_END_CEILING_HMIN: Final[int] = 22 * 60

#: 坐标碰撞阈（<50m 视为未查证——立项 §3.4 规则 5 表值）
COLLISION_METERS: Final[float] = 50.0

#: 选径距离阈（驾车/公交/步行按 slot 对距离选径——纯逻辑常量；transit/walking 为
#: amap.py 扩展位注册未实装，生产适配器对这两档调用即明确失败→该对降级 None）
WALK_MAX_METERS: Final[float] = 1500.0
TRANSIT_MAX_METERS: Final[float] = 8000.0

#: 婴幼儿年龄上限（TripPlan.party.children 年龄段——规则 11 判定域）
INFANT_MAX_AGE: Final[int] = 3

#: 室内场所名标记（规则 10「户外 slot」判定——name 含标记=室内；确定性白名单）
_INDOOR_NAME_MARKERS: Final[tuple[str, ...]] = (
    "博物馆", "美术馆", "科技馆", "纪念馆", "展览", "水族馆", "海洋馆",
    "天文馆", "图书馆", "剧院", "商场", "室内", "书店",
)

#: 高强度活动标记（立项 §3.4 规则 9「日出徒步/潜水/多绳距等清单」）
_HIGH_INTENSITY_MARKERS: Final[tuple[str, ...]] = (
    "日出", "徒步", "潜水", "深潜", "多绳距", "攀岩", "跳伞", "夜爬", "溯溪", "冲浪", "滑雪",
)

#: weekday 别名表（规则 8 closedDays 匹配——英文/周一/星期三 双语形态归一）
_WEEKDAY_ALIASES: Final[dict[str, int]] = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
    "周一": 0, "周二": 1, "周三": 2, "周四": 3, "周五": 4, "周六": 5, "周日": 6, "周天": 6,
    "星期一": 0, "星期二": 1, "星期三": 2, "星期四": 3, "星期五": 4, "星期六": 5, "星期日": 6, "星期天": 6,
}

#: amap 通道缺省超时（mcp.json 条目 timeout_s 缺失/非法回落——DEFAULT_AMAP_TIMEOUT_S
#: 契约 §2 钉值 30 同源；本模块独立常数避免 tools 包内私有引用）
_AMAP_DEFAULT_TIMEOUT_S: Final[float] = 30.0

# ── 类型面 ──

#: 规则 4 注入缝：真实耗时解析器（GCJ-02 对 → 分钟数；None=该对数据缺席→降级）
RouteTimeResolver = Callable[[GeoPoint, GeoPoint], Awaitable[int | None]]


# ── findings / registry ──


@dataclass(frozen=True)
class ConflictFinding:
    """冲突发现条目（钉定书 §5.1 形态；序列化面=state 键 travel_conflicts dict）。"""

    rule_id: str
    severity: Literal["hard", "soft"]
    entities: list[str] = field(default_factory=list)
    suggestion: str | None = None
    fixable: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "entities": list(self.entities),
            "suggestion": self.suggestion,
            "fixable": self.fixable,
        }


@dataclass(frozen=True)
class ConflictRule:
    """规则注册表条目（钉定书 §5.1 形态）。

    ``enabled``=注册表缺省：hard 恒 True；soft 两规则缺省 False（灰度）——运行态
    经 :func:`_effective_enabled` 读 spec 两开关求值。
    """

    rule_id: str
    severity: Literal["hard", "soft"]
    fixable: bool
    enabled: bool
    data_source: Literal["plan", "plan+config", "amap", "plan+weather"]
    check: Callable[[TripPlan, TravelConflictSpec, "_RuleContext"], Awaitable[list[ConflictFinding]]]


@dataclass(frozen=True)
class _RuleContext:
    """规则运行上下文（check 三参第三位——「…」扩展位；r4 消费 resolver）。"""

    route_time_resolver: RouteTimeResolver | None


# ── 时间/地理确定性工具（check/fix 两端共用——单一算术面）──


def _hmin(time_text: str) -> int:
    """HH:MM → 当日分钟数（模型层已锁格式；防御性回落 0）。"""
    try:
        hour, minute = time_text.split(":", 1)
        return int(hour) * 60 + int(minute)
    except (TypeError, ValueError):
        return 0


def _fmt_hmin(minutes: int) -> str:
    """当日分钟数 → HH:MM（钳 [0, 1439]）。"""
    clamped = max(0, min(int(minutes), 1439))
    return f"{clamped // 60:02d}:{clamped % 60:02d}"


def _sorted_slots(day: DayPlan) -> list[Slot]:
    return sorted(day.slots, key=lambda s: _hmin(s.time))


def _slot_token(index: int, slot: Slot) -> str:
    return f"slot:{index}:{slot.name}"


def _parse_token(entities: list[str], prefix: str) -> str | None:
    for entry in entities:
        if entry.startswith(prefix):
            return entry[len(prefix):]
    return None


def _weekday_no(date_text: str) -> int | None:
    """ISO 日期 → 0=周一..6=周日；非法形态 None（模型层已锁格式，防御面）。"""
    from datetime import date as _date

    try:
        return _date.fromisoformat(date_text).weekday()
    except (TypeError, ValueError):
        return None


def _closed_weekday_no(entry: str) -> int | None:
    return _WEEKDAY_ALIASES.get(entry.strip().lower())


def _haversine_m(a: GeoPoint, b: GeoPoint) -> float:
    """GCJ-02 两点直线距离（米）——大圈近似（坐标系局部畸变对阈值判定可忽略）。"""
    radius = 6371000.0
    lat1, lat2 = math.radians(a.lat), math.radians(b.lat)
    dlat = lat2 - lat1
    dlng = math.radians(b.lng - a.lng)
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(h)))


def _in_bbox(point: GeoPoint, bbox: BBox) -> bool:
    return bbox.sw.lng <= point.lng <= bbox.ne.lng and bbox.sw.lat <= point.lat <= bbox.ne.lat


def _is_indoor(name: str) -> bool:
    return any(marker in name for marker in _INDOOR_NAME_MARKERS)


def _shift_slots(day: DayPlan, delta_min: int) -> bool:
    """整日 slot 时序平移（钳 [0,1439]；delta<=0=零操作）。负向平移越界（<00:00）
    回退不应用——r2 前移不可解时保持原样（hard 留存待批次 5）。"""
    if delta_min == 0 or not day.slots:
        return False
    shifted: list[str] = []
    for slot in day.slots:
        target = _hmin(slot.time) + delta_min
        if target < 0:
            return False
        shifted.append(_fmt_hmin(target))
    for slot, time_text in zip(day.slots, shifted, strict=True):
        slot.time = time_text
    return True


def _remove_slot(day: DayPlan, name: str) -> bool:
    """按名移除 slot + 同名日引用（attractions/dining 列表一致性回写）。"""
    remaining = [s for s in day.slots if s.name != name]
    if len(remaining) == len(day.slots):
        return False
    day.slots = remaining
    for ref in (day.attractions, day.dining):
        if name in ref:
            ref.remove(name)
    return True


def _apply_backup_swap(plan: TripPlan, entity_name: str) -> int:
    """启用 backups[] 预置替补（r5/r7/r8/r9 修复动作共用——实体级移除+标注面登记）。

    命中 ``backups[].replaces == entity_name`` → 各域卡列表与 slot/日引用按名移除、
    disclosures 登记替补（转搜索建议卡语义：writer 渲染替补标注，卡数据不编造）。
    未命中/实体已不在 → 0（本轮不可解——hard 留存待批次 5 挂门）。
    """
    backup = next((b for b in plan.backups if b.replaces == entity_name), None)
    if backup is None:
        return 0
    removed = False
    if any(h.name == entity_name for h in plan.hotels):
        plan.hotels = [h for h in plan.hotels if h.name != entity_name]
        removed = True
    if any(a.name == entity_name for a in plan.attractions):
        plan.attractions = [a for a in plan.attractions if a.name != entity_name]
        removed = True
    if any(d.name == entity_name for d in plan.dining):
        plan.dining = [d for d in plan.dining if d.name != entity_name]
        removed = True
    if any(s.name == entity_name for s in plan.specialties):
        plan.specialties = [s for s in plan.specialties if s.name != entity_name]
        removed = True
    for day in plan.days:
        if _remove_slot(day, entity_name):
            removed = True
    if not removed:
        return 0
    plan.disclosures.append(
        f"已启用替补「{backup.with_}」（原「{backup.replaces}」触发条件：{backup.trigger}）"
    )
    return 1


# ── 规则 1：时刻锚定-到达（hard；fix=时段后移）──


def _arrival_available_hmin(day: DayPlan, plan: TripPlan, spec: TravelConflictSpec) -> int | None:
    """进城可用时刻 = outbound.recommended_arrival + min_transfer_buffer（判据唯一算术面）。"""
    outbound = next(
        (
            t
            for t in plan.transport
            if t.leg == "outbound" and t.date == day.date and t.recommended_arrival is not None
        ),
        None,
    )
    if outbound is None or outbound.recommended_arrival is None:
        return None
    return _hmin(outbound.recommended_arrival) + max(0, int(spec.min_transfer_buffer_min))


async def _check_r1(plan: TripPlan, spec: TravelConflictSpec, _ctx: _RuleContext) -> list[ConflictFinding]:
    findings: list[ConflictFinding] = []
    for day in plan.days:
        if day.archetype != "arrival" or not day.slots:
            continue
        available = _arrival_available_hmin(day, plan, spec)
        if available is None:
            continue
        first = _sorted_slots(day)[0]
        if _hmin(first.time) < available:
            findings.append(
                ConflictFinding(
                    rule_id="r1",
                    severity="hard",
                    entities=["day:" + day.date, _slot_token(0, first), "start_at:" + _fmt_hmin(available)],
                    suggestion=(
                        f"到达日「{day.date}」首个 slot（{first.time} {first.name}）早于进城可用时刻"
                        f" {_fmt_hmin(available)}（recommendedArrival+换乘buffer）——时段后移"
                    ),
                    fixable=True,
                )
            )
    return findings


# ── 规则 2：时刻锚定-返程（hard；fix=时段前移）──


def _departure_latest_end_hmin(day: DayPlan) -> int | None:
    if not day.slots:
        return None
    return max(_hmin(s.time) + s.duration_min for s in day.slots)


async def _check_r2(plan: TripPlan, spec: TravelConflictSpec, _ctx: _RuleContext) -> list[ConflictFinding]:
    findings: list[ConflictFinding] = []
    luggage = max(0, int(spec.min_transfer_buffer_min))
    for day in plan.days:
        if day.archetype != "departure" or not day.slots:
            continue
        ret = next(
            (
                t
                for t in plan.transport
                if t.leg == "return" and t.date == day.date and t.hard_cutoff is not None
            ),
            None,
        )
        if ret is None or ret.hard_cutoff is None:
            continue
        latest_end = _departure_latest_end_hmin(day)
        if latest_end is None:
            continue
        deadline = _hmin(ret.hard_cutoff)
        if latest_end + luggage > deadline:
            last = max(day.slots, key=lambda s: _hmin(s.time) + s.duration_min)
            findings.append(
                ConflictFinding(
                    rule_id="r2",
                    severity="hard",
                    entities=[
                        "day:" + day.date,
                        _slot_token(len(day.slots), last),
                        "cutoff:" + ret.hard_cutoff,
                        f"luggage_min:{luggage}",
                    ],
                    suggestion=(
                        f"返程日「{day.date}」末项结束 {latest_end}min + 行李 buffer {luggage}min"
                        f" 超硬截止 {ret.hard_cutoff}——时段前移"
                    ),
                    fixable=True,
                )
            )
    return findings


# ── 规则 3：每日密度（hard；fix=删超密度 slot / 补主锚）──


async def _check_r3(plan: TripPlan, spec: TravelConflictSpec, _ctx: _RuleContext) -> list[ConflictFinding]:
    findings: list[ConflictFinding] = []
    limits = dict(DEFAULT_DENSITY_LIMITS)
    for key, value in spec.density_limits.items():
        try:
            limits[str(key)] = max(1, int(value))
        except (TypeError, ValueError):
            continue  # 非法条目回落内置缺省
    for day in plan.days:
        anchor_hits = sum(1 for s in day.slots if s.name == day.lead_anchor)
        if not day.lead_anchor or anchor_hits != 1:
            findings.append(
                ConflictFinding(
                    rule_id="r3",
                    severity="hard",
                    entities=["day:" + day.date, "anchor"],
                    suggestion=(
                        f"「{day.date}」leadAnchor 每日恰一主锚不满足（{anchor_hits or 0} 命中）"
                        "——以时间序首个 slot 补主锚"
                    ),
                    fixable=True,
                )
            )
        limit = limits.get(plan.pace, DEFAULT_DENSITY_LIMITS.get(plan.pace, 4))
        if len(day.slots) > limit:
            findings.append(
                ConflictFinding(
                    rule_id="r3",
                    severity="hard",
                    entities=["day:" + day.date, f"limit:{limit}", f"count:{len(day.slots)}"],
                    suggestion=(
                        f"「{day.date}」slot 数 {len(day.slots)} 超 pace={plan.pace} 密度档 {limit}"
                        "——按时间序删超密度 slot"
                    ),
                    fixable=True,
                )
            )
    return findings


# ── 规则 4：时长可行性（hard；数据源=amap；fix=buffer 拉长）──

_R4_DEGRADED_SUGGESTION: Final[str] = (
    "data_tier=unverified：amap 通道缺席/熔断开路——时段可行性未实测"
    "（规则 r4 降级跳过，不产 hard 冲突；errors 留痕 amap_unavailable）"
)


async def _resolve_pair_minutes(
    ctx: _RuleContext, origin: GeoPoint, destination: GeoPoint
) -> int | None:
    resolver = ctx.route_time_resolver
    if resolver is None:
        return None
    try:
        return await resolver(origin, destination)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 —— 单对解析失败=该对数据缺席（降级面）
        return None


async def _check_r4(plan: TripPlan, spec: TravelConflictSpec, ctx: _RuleContext) -> list[ConflictFinding]:
    findings: list[ConflictFinding] = []
    for day in plan.days:
        slots = _sorted_slots(day)
        if not slots:
            continue
        degraded = False
        for index in range(len(slots) - 1):
            current, nxt = slots[index], slots[index + 1]
            gap = _hmin(nxt.time) - (_hmin(current.time) + current.duration_min)
            need = await _resolve_pair_minutes(ctx, current.coord, nxt.coord)
            if need is None:
                degraded = True
                continue
            if gap < need:
                findings.append(
                    ConflictFinding(
                        rule_id="r4",
                        severity="hard",
                        entities=[
                            "day:" + day.date,
                            _slot_token(index + 1, nxt),
                            f"need_min:{need}",
                            f"gap_min:{gap}",
                        ],
                        suggestion=(
                            f"「{day.date}」{current.name}→{nxt.name} 间隙 {gap}min < 实测路线耗时"
                            f" {need}min——buffer 拉长并时序后移"
                        ),
                        fixable=True,
                    )
                )
        if degraded and len(slots) > 1:
            findings.append(
                ConflictFinding(
                    rule_id="r4",
                    severity="soft",
                    entities=["data_tier=unverified", "day:" + day.date],
                    suggestion=_R4_DEGRADED_SUGGESTION,
                    fixable=False,
                )
            )
        total = sum(s.duration_min + s.buffer_min for s in slots)
        window = _DAY_END_CEILING_HMIN - _hmin(slots[0].time)
        if total > window:
            findings.append(
                ConflictFinding(
                    rule_id="r4",
                    severity="hard",
                    entities=["day:" + day.date, f"total_min:{total}", f"window_min:{window}"],
                    suggestion=(
                        f"「{day.date}」Σ(slot+buffer)={total}min 超日有效时长窗口 {window}min"
                        "（首slot→22:00）——不可自动修复，须人工调整"
                    ),
                    fixable=False,
                )
            )
    return findings


# ── 规则 5：地理一致性（hard；fix=移除未验证项→转搜索建议卡 / backup 替补）──


async def _check_r5(plan: TripPlan, _spec: TravelConflictSpec, _ctx: _RuleContext) -> list[ConflictFinding]:
    findings: list[ConflictFinding] = []
    bbox = plan.destination.bbox
    for day in plan.days:
        day_trip = day.archetype == "day-trip"
        slots = _sorted_slots(day)
        for index, slot in enumerate(slots):
            if not day_trip and not _in_bbox(slot.coord, bbox):
                findings.append(
                    ConflictFinding(
                        rule_id="r5",
                        severity="hard",
                        entities=["day:" + day.date, _slot_token(index, slot), "reason:coord_out_of_bbox"],
                        suggestion=(
                            f"「{day.date}」slot「{slot.name}」坐标出 destination.bbox"
                            "（跨城 slot 仅限 day-trip）——移除未验证项转搜索建议卡"
                        ),
                        fixable=True,
                    )
                )
        for i in range(len(slots)):
            for j in range(i + 1, len(slots)):
                if _haversine_m(slots[i].coord, slots[j].coord) < COLLISION_METERS:
                    findings.append(
                        ConflictFinding(
                            rule_id="r5",
                            severity="hard",
                            entities=[
                                "day:" + day.date,
                                _slot_token(i, slots[i]),
                                _slot_token(j, slots[j]),
                                "reason:near_dup",
                            ],
                            suggestion=(
                                f"「{day.date}」slot「{slots[i].name}」与「{slots[j].name}」"
                                f"相距 <{COLLISION_METERS:g}m（视为未查证）——移除后项转搜索建议卡"
                            ),
                            fixable=True,
                        )
                    )
    for hotel in plan.hotels:
        if not _in_bbox(hotel.coord, bbox):
            findings.append(
                ConflictFinding(
                    rule_id="r5",
                    severity="hard",
                    entities=["hotel:" + hotel.name, "reason:coord_out_of_bbox"],
                    suggestion=f"酒店「{hotel.name}」坐标出 bbox——启用 backups 替补",
                    fixable=True,
                )
            )
    return findings


# ── 规则 6：预算（hard、fixable=False——须 HITL，MVP 不自动修）──


async def _check_r6(plan: TripPlan, _spec: TravelConflictSpec, _ctx: _RuleContext) -> list[ConflictFinding]:
    overage = plan.budget.overage_percent
    if overage > OVERAGE_HARD_THRESHOLD:
        return [
            ConflictFinding(
                rule_id="r6",
                severity="hard",
                entities=[f"overage_percent:{overage:.4f}", f"threshold:{OVERAGE_HARD_THRESHOLD:.4f}"],
                suggestion=(
                    f"预算超支 {overage:.1%} 超 {OVERAGE_HARD_THRESHOLD:.0%} 硬阈——须 HITL 确认"
                    "（批次 4 不挂起：conflicts[] 留存待批次 5 trip_approval 挂门）"
                ),
                fixable=False,
            )
        ]
    return []


# ── 规则 7：预订可行性（hard；fix=启用 backups 替补 / 换备选酒店）──


async def _check_r7(plan: TripPlan, _spec: TravelConflictSpec, _ctx: _RuleContext) -> list[ConflictFinding]:
    findings: list[ConflictFinding] = []
    for card in plan.attractions:
        visit = card.visit_date or plan.start_date
        booking = card.booking
        if booking.must_book_by is not None and booking.must_book_by < plan.start_date:
            findings.append(
                ConflictFinding(
                    rule_id="r7",
                    severity="hard",
                    entities=["attraction:" + card.name, f"must_book_by:{booking.must_book_by}"],
                    suggestion=(
                        f"景点「{card.name}」预订截止 {booking.must_book_by} 早于出行日"
                        f" {plan.start_date}（提前量不足）——启用 backups 替补"
                    ),
                    fixable=True,
                )
            )
        elif booking.release is not None and booking.release > visit:
            findings.append(
                ConflictFinding(
                    rule_id="r7",
                    severity="hard",
                    entities=["attraction:" + card.name, f"release:{booking.release}"],
                    suggestion=(
                        f"景点「{card.name}」放票日 {booking.release} 晚于到访日 {visit}"
                        "——启用 backups 替补"
                    ),
                    fixable=True,
                )
            )
    for hotel in plan.hotels:
        booking = hotel.booking
        if booking is None:
            continue
        if booking.must_book_by is not None and booking.must_book_by < plan.start_date:
            findings.append(
                ConflictFinding(
                    rule_id="r7",
                    severity="hard",
                    entities=["hotel:" + hotel.name, f"must_book_by:{booking.must_book_by}"],
                    suggestion=(
                        f"酒店「{hotel.name}」预订截止 {booking.must_book_by} 早于出行日"
                        "——换备选酒店（backups 替补）"
                    ),
                    fixable=True,
                )
            )
        elif booking.release is not None and hotel.check_in is not None and booking.release > hotel.check_in:
            findings.append(
                ConflictFinding(
                    rule_id="r7",
                    severity="hard",
                    entities=["hotel:" + hotel.name, f"release:{booking.release}"],
                    suggestion=f"酒店「{hotel.name}」放票日 {booking.release} 晚于入住日——换备选酒店",
                    fixable=True,
                )
            )
    return findings


# ── 规则 8：营业冲突（hard；fix=换 backup / 调 slot 日期）──


async def _check_r8(plan: TripPlan, _spec: TravelConflictSpec, _ctx: _RuleContext) -> list[ConflictFinding]:
    findings: list[ConflictFinding] = []
    for card in plan.dining:
        status = card.operating_status
        if not status.verified:
            findings.append(
                ConflictFinding(
                    rule_id="r8",
                    severity="hard",
                    entities=["dining:" + card.name, "reason:operating_unverified"],
                    suggestion=(
                        f"餐厅「{card.name}」营业状态未验证（verified=False，Strict 层禁编造）"
                        "——启用 backups 替补"
                    ),
                    fixable=True,
                )
            )
        closed = {no for no in (_closed_weekday_no(entry) for entry in status.closed_days) if no is not None}
        if not closed:
            continue
        for day in plan.days:
            if card.name not in day.dining:
                continue  # 未排入该日——零误报
            weekday = _weekday_no(day.date)
            if weekday is not None and weekday in closed:
                findings.append(
                    ConflictFinding(
                        rule_id="r8",
                        severity="hard",
                        entities=["dining:" + card.name, "day:" + day.date, "reason:closed_day"],
                        suggestion=(
                            f"餐厅「{card.name}」休业日撞 {day.date} 排期——换 backup 或调 slot 日期"
                        ),
                        fixable=True,
                    )
                )
    return findings


# ── 规则 9：强度（hard；fix=backups 替补——降档/拆日 的确定性子集）──


async def _check_r9(plan: TripPlan, _spec: TravelConflictSpec, _ctx: _RuleContext) -> list[ConflictFinding]:
    findings: list[ConflictFinding] = []
    for day in plan.days:
        drive = day.self_drive
        if drive is not None and drive.driving_time > drive.ceiling_min:
            findings.append(
                ConflictFinding(
                    rule_id="r9",
                    severity="hard",
                    entities=["day:" + day.date, f"driving_min:{drive.driving_time}", f"ceiling_min:{drive.ceiling_min}"],
                    suggestion=(
                        f"「{day.date}」自驾 {drive.driving_time}min 超 intake 上限 {drive.ceiling_min}min"
                        "——降档/拆日（确定性子集：启用 backups 替补）"
                    ),
                    fixable=True,
                )
            )
    if plan.pace != "leisurely":
        return findings
    for day in plan.days:
        for slot in day.slots:
            marker = next((m for m in _HIGH_INTENSITY_MARKERS if m in slot.name), None)
            if marker is not None:
                findings.append(
                    ConflictFinding(
                        rule_id="r9",
                        severity="hard",
                        entities=["day:" + day.date, _slot_token(0, slot), f"marker:{marker}"],
                        suggestion=(
                            f"「{day.date}」pace=leisurely 撞高强度活动「{slot.name}」（{marker}）"
                            "——降档或拆日（确定性子集：启用 backups 替补）"
                        ),
                        fixable=True,
                    )
                )
    return findings


# ── 规则 10：天气联动（soft、缺省关；建议性——fixable=False 不驱动回路）──


async def _check_r10(plan: TripPlan, spec: TravelConflictSpec, _ctx: _RuleContext) -> list[ConflictFinding]:
    findings: list[ConflictFinding] = []
    threshold = int(spec.weather_pp_threshold)
    for day in plan.days:
        weather = day.weather
        if weather is None:
            continue
        triggered = weather.precip_prob >= threshold or bool(weather.warning)
        if not triggered:
            continue
        outdoor = [s for s in _sorted_slots(day) if not _is_indoor(s.name)]
        if not outdoor:
            continue
        findings.append(
            ConflictFinding(
                rule_id="r10",
                severity="soft",
                entities=["day:" + day.date] + [_slot_token(i, s) for i, s in enumerate(outdoor)],
                suggestion=(
                    f"「{day.date}」降水概率 {weather.precip_prob}% ≥ 阈 {threshold}%"
                    f"{('；预警：' + weather.warning) if weather.warning else ''}"
                    "——建议换 backups 室内替代或标 weather-buffer 日"
                ),
                fixable=False,  # 建议性：soft 产出不进触发条件、不驱动修复回路
            )
        )
    return findings


# ── 规则 11：婴幼午休窗（soft、缺省关；建议性——fixable=False 不驱动回路）──


async def _check_r11(plan: TripPlan, spec: TravelConflictSpec, _ctx: _RuleContext) -> list[ConflictFinding]:
    if not any(0 <= age <= INFANT_MAX_AGE for age in plan.party.children):
        return []
    findings: list[ConflictFinding] = []
    limit = int(spec.child_rest_outdoor_max_min)
    for day in plan.days:
        slots = _sorted_slots(day)
        longest = 0
        run = 0
        for slot in slots:
            if _is_indoor(slot.name):
                run = 0
                continue
            run += slot.duration_min
            longest = max(longest, run)
        if longest > limit:
            findings.append(
                ConflictFinding(
                    rule_id="r11",
                    severity="soft",
                    entities=["day:" + day.date, f"outdoor_min:{longest}", f"limit_min:{limit}"],
                    suggestion=(
                        f"「{day.date}」连续户外 {longest}min 超婴幼阈值 {limit}min"
                        "——建议插入午休缓冲"
                    ),
                    fixable=False,  # 建议性：soft 产出不进触发条件、不驱动修复回路
                )
            )
    return findings


# ── 规则注册表（11 条——立项 §3.4 表序 1:1；模块级单一定义）──

RULE_REGISTRY: Final[tuple[ConflictRule, ...]] = (
    ConflictRule("r1", "hard", True, True, "plan", _check_r1),
    ConflictRule("r2", "hard", True, True, "plan", _check_r2),
    ConflictRule("r3", "hard", True, True, "plan+config", _check_r3),
    ConflictRule("r4", "hard", True, True, "amap", _check_r4),
    ConflictRule("r5", "hard", True, True, "plan", _check_r5),
    ConflictRule("r6", "hard", False, True, "plan", _check_r6),
    ConflictRule("r7", "hard", True, True, "plan", _check_r7),
    ConflictRule("r8", "hard", True, True, "plan", _check_r8),
    ConflictRule("r9", "hard", True, True, "plan+config", _check_r9),
    ConflictRule("r10", "soft", True, False, "plan+weather", _check_r10),
    ConflictRule("r11", "soft", True, False, "plan+config", _check_r11),
)


def _effective_enabled(rule: ConflictRule, spec: TravelConflictSpec) -> bool:
    """运行态启停求值：hard 恒开；soft 两规则读 spec.travel.conflict 两开关
    （StrictBool——validator.py:980/982 在位，kill switch 严格布尔单键热更）。"""
    if rule.severity == "hard":
        return True
    if rule.rule_id == "r10":
        return bool(spec.weather_rule_enabled)
    if rule.rule_id == "r11":
        return bool(spec.child_rest_enabled)
    return rule.enabled


# ── 修复动作集（按 rule_id 的确定性函数 map——零 LLM，§5.2）──


def _fix_r1(plan: TripPlan, finding: ConflictFinding) -> int:
    date = _parse_token(finding.entities, "day:")
    start_at = _parse_token(finding.entities, "start_at:")
    if not date or not start_at:
        return 0
    day = next((d for d in plan.days if d.date == date), None)
    if day is None or not day.slots:
        return 0
    delta = _hmin(start_at) - _hmin(_sorted_slots(day)[0].time)
    if delta <= 0:
        return 0  # 已后移到位（幂等）
    return 1 if _shift_slots(day, delta) else 0


def _fix_r2(plan: TripPlan, finding: ConflictFinding) -> int:
    date = _parse_token(finding.entities, "day:")
    cutoff_text = _parse_token(finding.entities, "cutoff:")
    luggage_text = _parse_token(finding.entities, "luggage_min:")
    if not date or not cutoff_text or luggage_text is None:
        return 0
    day = next((d for d in plan.days if d.date == date), None)
    if day is None or not day.slots:
        return 0
    latest_end = _departure_latest_end_hmin(day)
    if latest_end is None:
        return 0
    delta = latest_end + int(luggage_text) - _hmin(cutoff_text)
    if delta <= 0:
        return 0  # 已前移到位（幂等）
    return 1 if _shift_slots(day, -delta) else 0


def _fix_r3(plan: TripPlan, finding: ConflictFinding) -> int:
    date = _parse_token(finding.entities, "day:")
    if not date:
        return 0
    day = next((d for d in plan.days if d.date == date), None)
    if day is None:
        return 0
    if "anchor" in finding.entities:
        slots = _sorted_slots(day)
        if not slots:
            return 0
        day.lead_anchor = slots[0].name
        return 1
    limit_text = _parse_token(finding.entities, "limit:")
    if limit_text is None or not day.slots:
        return 0
    try:
        limit = max(1, int(limit_text))
    except ValueError:
        return 0
    if len(day.slots) <= limit:
        return 0  # 已删减到位（幂等）
    kept = _sorted_slots(day)[:limit]
    day.slots = kept
    if day.lead_anchor not in {s.name for s in kept}:
        day.lead_anchor = kept[0].name  # 主锚随删减同步（防下轮 r3 锚误报）
    return 1


def _fix_r4(plan: TripPlan, finding: ConflictFinding) -> int:
    date = _parse_token(finding.entities, "day:")
    need_text = _parse_token(finding.entities, "need_min:")
    gap_text = _parse_token(finding.entities, "gap_min:")
    slot_ref = next((e for e in finding.entities if e.startswith("slot:")), None)
    if not date or need_text is None or gap_text is None or slot_ref is None:
        return 0
    day = next((d for d in plan.days if d.date == date), None)
    if day is None:
        return 0
    slots = _sorted_slots(day)
    _, _, slot_name = slot_ref.split(":", 2)
    index = next((i for i, s in enumerate(slots) if s.name == slot_name), None)
    if index is None or index == 0:
        return 0
    try:
        need, gap = int(need_text), int(gap_text)
    except ValueError:
        return 0
    deficit = max(0, need - gap)
    slots[index].buffer_min = max(slots[index].buffer_min, need)  # buffer 拉长
    if deficit > 0:
        shifted: list[str] = []
        for slot in slots[index:]:
            target = _hmin(slot.time) + deficit
            if target > 1439:
                return 0  # 后移越界（不可解本轮）——buffer 已拉长，冲突复检收敛
            shifted.append(_fmt_hmin(target))
        for slot, time_text in zip(slots[index:], shifted, strict=True):
            slot.time = time_text
    return 1


def _fix_r5(plan: TripPlan, finding: ConflictFinding) -> int:
    hotel_ref = _parse_token(finding.entities, "hotel:")
    if hotel_ref is not None:
        return _apply_backup_swap(plan, hotel_ref)
    date = _parse_token(finding.entities, "day:")
    slot_refs = [e for e in finding.entities if e.startswith("slot:")]  # 原始 token（slot:<idx>:<name>）
    if not date or not slot_refs:
        return 0
    day = next((d for d in plan.days if d.date == date), None)
    if day is None:
        return 0
    slots = _sorted_slots(day)
    removed_any = False
    # near_dup（双实体）：移除时间序后项；bbox（单实体）：直接移除
    names = [ref.split(":", 2)[2] for ref in slot_refs]
    target_names = names[-1:] if len(names) > 1 else names
    for name in target_names:
        slot = next((s for s in slots if s.name == name), None)
        if slot is None:
            continue
        if _remove_slot(day, slot.name):
            removed_any = True
            plan.disclosures.append(
                f"搜索建议：「{slot.name}」未查证（{date} 已移出行程）——请人工检索后补排"
            )
    return 1 if removed_any else 0


def _fix_r7(plan: TripPlan, finding: ConflictFinding) -> int:
    entity = _parse_token(finding.entities, "attraction:") or _parse_token(finding.entities, "hotel:")
    if not entity:
        return 0
    return _apply_backup_swap(plan, entity)


def _fix_r8(plan: TripPlan, finding: ConflictFinding) -> int:
    entity = _parse_token(finding.entities, "dining:")
    if not entity:
        return 0
    return _apply_backup_swap(plan, entity)


def _fix_r9(plan: TripPlan, finding: ConflictFinding) -> int:
    slot_ref = next((e for e in finding.entities if e.startswith("slot:")), None)
    if slot_ref is not None:
        applied = _apply_backup_swap(plan, slot_ref.split(":", 2)[2])
        if applied:
            return applied
    # self_drive 超 ceiling（day 实体）：无 slot 级替补面——本轮不可解（hard 留存）
    return 0


#: rule_id → 确定性修复函数（r6 fixable=False 无项；r10/r11 建议性不修复——
#: soft 产出不进触发条件、不驱动回路；r2 前移越界/r9 无替补=该轮不可解，冲突
#: 留存待批次 5 挂门）
_FIX_ACTIONS: Final[dict[str, Callable[[TripPlan, ConflictFinding], int]]] = {
    "r1": _fix_r1,
    "r2": _fix_r2,
    "r3": _fix_r3,
    "r4": _fix_r4,
    "r5": _fix_r5,
    "r7": _fix_r7,
    "r8": _fix_r8,
    "r9": _fix_r9,
}


# ── 节点：conflict_check（零 LLM；r4 消费 amap resolver）──


def _resolve_conflict_spec(spec_payload: Any, errors_out: list[dict[str, str]]) -> TravelConflictSpec:
    """轮内 spec 快照 → TravelConflictSpec（节缺失=内置缺省；StrictBool 拒收等
    非法形态=整体回落缺省 + errors 留痕——guard 不抛）。"""
    travel = spec_payload.get("travel") if isinstance(spec_payload, Mapping) else None
    section = travel.get("conflict") if isinstance(travel, Mapping) else None
    if isinstance(section, Mapping) and section:
        try:
            return TravelConflictSpec.model_validate(dict(section))
        except ValidationError:
            errors_out.append({"stage": "conflict", "reason": "conflict_spec_invalid"})
    return TravelConflictSpec()


def conflict_check_node(
    *, route_time_resolver: RouteTimeResolver | None = None
):
    """conflict_check 节点工厂——``route_time_resolver`` 为规则 4 注入缝（钉定书
    §5.3 构造参数口径：单测 mock 零网络；生产=``default_route_time_resolver`` 适配
    器，经 configurable 的 registry/mcp_snapshot 注入面构造；configurable 缺席路径
    每次调用重建 resolver（独立 budget 实例随之 per-call 重建——回路 ≤3 轮上限内
    不跨轮累计；需要轮级累计的装配面经 factory 显式注入复用实例）。state 形参以
    ``Mapping`` 承载（TravelState 装配面满足 Mapping——节点内 dict(state) 快照
    防御读取，travel_plan/travel_conflict_round 的 TravelState 声明面归统筹路）。"""

    async def conflict_check(state: Mapping[str, Any], config: RunnableConfig | None = None) -> dict[str, Any]:
        emit_stage("conflict", "running")
        snapshot: dict[str, Any] = dict(state)
        round_no = int(snapshot.get("travel_conflict_round") or 0) + 1  # 入口 +1（初始 0）
        errors_out: list[dict[str, str]] = []
        raw_plan = snapshot.get("travel_plan")
        if not isinstance(raw_plan, Mapping) or not raw_plan:
            errors_out.append({"stage": "conflict", "reason": "plan_missing"})
            return {
                "travel_conflicts": [],
                "travel_conflict_round": round_no,
                "errors": errors_out,
            }
        spec = _resolve_conflict_spec(snapshot.get("spec"), errors_out)
        try:
            plan = TripPlan.model_validate(dict(raw_plan))
        except ValidationError:
            errors_out.append({"stage": "conflict", "reason": "plan_invalid"})
            return {
                "travel_conflicts": [],
                "travel_conflict_round": round_no,
                "errors": errors_out,
            }

        resolver = route_time_resolver
        if resolver is None:
            # 生产缺省：configurable 注入面（B4-02 评审修复：键名=tools_registry——
            # turn_service.py 生产注入同名面，deep_research/deep_supplement/
            # web_search 同缝消费者；mcp_snapshot 同块注入 B4-01）构造 AmapChannel
            # 适配器；注入缺席（如单测直调）→ 恒 None → r4 降级路径。
            configurable = (config or {}).get("configurable") or {}
            resolver = default_route_time_resolver(
                registry=configurable.get("tools_registry"),
                mcp_snapshot=configurable.get("mcp_snapshot"),
            )
        ctx = _RuleContext(route_time_resolver=resolver)
        findings: list[ConflictFinding] = []
        for rule in RULE_REGISTRY:
            if not _effective_enabled(rule, spec):
                continue
            findings.extend(await rule.check(plan, spec, ctx))
        if any(f.rule_id == "r4" and f.severity == "soft" and not f.fixable for f in findings):
            errors_out.append({"stage": "conflict", "reason": "amap_unavailable"})
        result: dict[str, Any] = {
            "travel_conflicts": [f.to_dict() for f in findings],
            "travel_conflict_round": round_no,
        }
        if errors_out:
            result["errors"] = errors_out
        return result

    return conflict_check


#: 图装配缺省节点（生产经 conflict_check_node 注入 AmapChannel 适配器——接线批）
conflict_check = conflict_check_node()


# ── 节点：conflict_resolve（零 LLM 零 IO 确定性修复）──


# ── trip_approval 挂门（travel 批次 5——钉定书 §三 A3；api.md §7.2:1167 形状）──


def trip_gate_verdict_of(
    hard_findings: list[Mapping[str, Any]], *, transport_options: list[Mapping[str, Any]]
) -> str:
    """触发源判定（verdict 列留痕，varchar(12) 容量内）：

    - ``budget``=预算超支触发（r6 非 fixable——须 HITL 确认，立项 §3.4 表值 15%）；
    - ``transport``=交通多解待选（transport_options 非空——**MVP 不可达时空转零键**：
      TripPlan.transport 多腿方案/统筹标注为源，实施批评审钉字；options 缺席恒不判
      transport）；
    - ``conflict``=硬冲突 ≤3 轮未解（round≥3 或仅 non-fixable hard）。"""
    if any(str(f.get("rule_id")) == "r6" for f in hard_findings):
        return "budget"
    if transport_options:
        return "transport"
    return "conflict"


def assemble_trip_gate_payload(
    snapshot: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, str]:
    """挂门载荷组装（conflict_resolve 消费——api.md §2.13/§7.2 travel 形态逐字）。

    返回 ``(payload, verdict)``：payload=契约四键形态（无内部键——直接落
    turn_approvals.gate_payload）；verdict=触发源 budget|transport|conflict（payload
    为 None 时 ""）。

    ``{schema_version: 2, kind: "trip_approval", conflicts[], budget_overage?,
    transport_options[]}``。

    挂点判据（与 route_after_conflict 挂点臂同构）：存在 hard 冲突 ∧（round≥
    CONFLICT_LOOP_MAX ∨ 无 fixable hard——仅 non-fixable 如 r6/r4-window/r9）。
    零 hard / 回路轮（round<3 且有 fixable 待复检）→ (None, "")（键可省，
    TurnRunner 不挂门）。conflicts[] 仅承载 hard 条目（soft 建议性不进门）；
    budget_overage 自 plan.budget.overage_percent 透传（超 0 才携带——键可省）；
    transport_options MVP 恒空列表（不可达空转零键——A3 钉定）。"""
    findings = snapshot.get("travel_conflicts")
    if not isinstance(findings, list):
        return None, ""
    hard = [
        f
        for f in findings
        if isinstance(f, Mapping) and f.get("severity") == "hard"
    ]
    if not hard:
        return None, ""
    round_no = int(snapshot.get("travel_conflict_round") or 0)
    has_fixable = any(f.get("fixable") is True for f in hard)
    if round_no < CONFLICT_LOOP_MAX and has_fixable:
        return None, ""  # 回路轮——复检未收敛，不挂门
    plan = snapshot.get("travel_plan")
    budget_overage = 0.0
    if isinstance(plan, Mapping):
        budget = plan.get("budget")
        if isinstance(budget, Mapping):
            try:
                budget_overage = float(budget.get("overage_percent") or 0.0)
            except (TypeError, ValueError):
                budget_overage = 0.0
    conflicts_payload = [
        {
            "rule_id": str(f.get("rule_id")),
            "severity": "hard",
            "entities": [str(e) for e in (f.get("entities") or []) if e],
            **({"suggestion": str(f["suggestion"])} if f.get("suggestion") else {}),
        }
        for f in hard
    ]
    # MVP 不可达空转零键：transport_options 无源恒空（多解形态挂门组装归实施批评审钉字）
    transport_options: list[Mapping[str, Any]] = []
    verdict = trip_gate_verdict_of(hard, transport_options=transport_options)
    payload: dict[str, Any] = {
        "schema_version": TRIP_GATE_PAYLOAD_SCHEMA_VERSION,
        "kind": TRIP_GATE_KIND,
        "conflicts": conflicts_payload,
        "transport_options": [],
    }
    if budget_overage > 0:
        payload["budget_overage"] = budget_overage
    return payload, verdict


def conflict_resolve(state: Mapping[str, Any], config: RunnableConfig | None = None) -> dict[str, Any]:
    """修复动作执行 + 修复处数回填（``stage(conflict,done).extra={"fixed": N}``——
    api.md §7.4 冻结例形态；travel_fixed 同源）。plan 缺席/非法=零修复直通（不阻塞）。
    修复后**复检=回 conflict_check 全量重跑**（非增量——route 判据驱动回路）。"""
    snapshot: dict[str, Any] = dict(state)
    raw_plan = snapshot.get("travel_plan")
    findings = snapshot.get("travel_conflicts")
    if not isinstance(raw_plan, Mapping) or not raw_plan or not isinstance(findings, list):
        emit_stage("conflict", "done", extra={"fixed": 0})
        return {"travel_fixed": 0}
    try:
        plan = TripPlan.model_validate(dict(raw_plan))
    except ValidationError:
        emit_stage("conflict", "done", extra={"fixed": 0})
        return {"travel_fixed": 0}
    by_alias = "startDate" in raw_plan  # artifact（camelCase）形态探针——同形态回写
    fixed = 0
    for item in findings:
        if not isinstance(item, Mapping) or item.get("fixable") is not True:
            continue
        action = _FIX_ACTIONS.get(str(item.get("rule_id")))
        if action is None:
            continue
        entities = [str(e) for e in item.get("entities") or [] if e]
        finding = ConflictFinding(
            rule_id=str(item.get("rule_id")),
            severity="hard" if item.get("severity") == "hard" else "soft",
            entities=entities,
            suggestion=str(item["suggestion"]) if item.get("suggestion") is not None else None,
            fixable=True,
        )
        fixed += action(plan, finding)
    emit_stage("conflict", "done", extra={"fixed": fixed})
    # 批次 5 trip_approval 挂门载荷（A3）：修复后仍有未解 hard（round≥帽值或仅
    # non-fixable）→ 组装挂点载荷；每轮恒写两键（None 显式清前轮回残留——LastValue
    # 通道语义），TurnRunner 只在图终态挂点臂消费。
    gate_payload, gate_verdict = assemble_trip_gate_payload(
        {
            "travel_conflicts": findings,
            "travel_plan": plan.model_dump(by_alias=True) if by_alias else plan.model_dump(),
            "travel_conflict_round": snapshot.get("travel_conflict_round") or 0,
        }
    )
    result: dict[str, Any] = {
        "travel_fixed": fixed,
        "trip_gate_payload": gate_payload,
        "trip_gate_verdict": gate_verdict,
    }
    if fixed:
        result["travel_plan"] = plan.model_dump(by_alias=True) if by_alias else plan.model_dump()
    return result


# ── 条件边：route_after_conflict（回路/挂点判据——钉定书 §三 A1 三叉扩）──


def route_after_conflict(state: Mapping[str, Any]) -> str:
    """conflict_resolve 出条件边三叉（批次 4 回路判据逐字保留+挂点臂扩员）：

    - ``round < CONFLICT_LOOP_MAX ∧ 存在 fixable 未解 hard 冲突`` → 回 conflict_check
      （≤3 轮回路——既有判据逐字节不动）；
    - 存在未解 hard（round≥帽值 或 仅 non-fixable 如 r6/r4-window/r9）→
      ``trip_approval_wait`` 挂点（trip_approval 门——批次 4 出票带标注收口形态
      随挂点启用而退役，hard 不再直通 writer）；
    - else（零 hard / soft-only）→ travel_writer。"""
    snapshot: dict[str, Any] = dict(state)
    round_no = int(snapshot.get("travel_conflict_round") or 0)
    findings = snapshot.get("travel_conflicts")
    hard_findings = (
        [f for f in findings if isinstance(f, Mapping) and f.get("severity") == "hard"]
        if isinstance(findings, list)
        else []
    )
    unresolved_fixable = any(f.get("fixable") is True for f in hard_findings)
    if round_no < CONFLICT_LOOP_MAX and unresolved_fixable:
        return "conflict_check"
    if hard_findings:
        return "trip_approval_wait"
    return "travel_writer"


# ── 规则 4 生产适配器（default_route_time_resolver——AmapChannel 适配）──


def _fmt_coord(point: GeoPoint) -> str:
    return f"{point.lng:.6f},{point.lat:.6f}"


def _as_geo(value: GeoPoint | Mapping[str, Any]) -> GeoPoint:
    """坐标入参归一（GeoPoint 直用；Mapping 形态防御转换——resolver seam 直调面）。"""
    if isinstance(value, GeoPoint):
        return value
    return GeoPoint.model_validate(dict(value))


def _select_mode(origin: GeoPoint, destination: GeoPoint) -> str:
    """按相邻 slot 对直线距离选径（驾车/公交/步行——纯逻辑阈；transit/walking 为
    amap.py 扩展位注册未实装：生产适配器对这两档调用即 AmapToolError 明确失败，
    该对降级 None——扩容归 tools/travel 域白名单增列+实装分支）。"""
    distance = _haversine_m(origin, destination)
    if distance <= WALK_MAX_METERS:
        return "walking"
    if distance <= TRANSIT_MAX_METERS:
        return "transit"
    return "driving"


def _duration_minutes(payload: Mapping[str, Any]) -> int | None:
    """路径规划出参 → 分钟数（paths[0].duration 秒；transit 形态回退 transits[0]）；
    畸形形态=None（该对降级——不产假数据）。"""
    route = payload.get("route")
    if not isinstance(route, Mapping):
        return None
    for list_key in ("paths", "transits"):
        entries = route.get(list_key)
        if isinstance(entries, list) and entries:
            duration = entries[0].get("duration") if isinstance(entries[0], Mapping) else None
            try:
                return max(0, -(-int(str(duration)) // 60))  # ceil 秒→分
            except (TypeError, ValueError):
                continue
    return None


def default_route_time_resolver(
    *,
    registry: Any | None,
    mcp_snapshot: Mapping[str, Any] | None,
    breaker: CircuitBreaker | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> Callable[[GeoPoint, GeoPoint], Coroutine[Any, Any, int | None]]:
    """生产缺省 resolver 工厂（§5.3）：registry.acquire_tool_family("amap") →
    AmapChannel(family, timeout_s, breaker, clock)（计账唯一收口 call_raw）+ 独立
    ToolCallBudget 实例（amap_route=30 内置常量——不占专家 budget）。

    G3/降级门（钉定书 §十.6 同款语义）：mcp.json amap ``enabled != true`` / registry
    缺席 / 族装载缺席（SearchChainUnavailable/AmapLoadError 族收口 None）→ 恒 None
    ——r4 整条降级跳过（说明性条目 + errors 留痕，不产 hard 不阻塞）。单通道惰性
    构造一次复用；预算耗尽/单对调用失败=该对 None（不中断其余对）。本工厂零物理
    外呼（构造期零 IO——外呼仅在 resolver 调用时发生）。"""

    channel_box: dict[str, AmapChannel | None] = {}
    budget = ToolCallBudget({"amap_route": CONFLICT_AMAP_ROUTE_LIMIT})

    async def _channel() -> AmapChannel | None:
        if "value" in channel_box:
            return channel_box["value"]
        channel: AmapChannel | None = None
        servers = mcp_snapshot.get("servers") if isinstance(mcp_snapshot, Mapping) else None
        entry = servers.get("amap") if isinstance(servers, Mapping) else None
        if (
            isinstance(entry, Mapping)
            and entry.get("enabled") is True  # G3 门：enabled != true 零装载
            and registry is not None
            and hasattr(registry, "acquire_tool_family")
        ):
            try:
                family = await registry.acquire_tool_family("amap")
                try:
                    timeout_s = float(entry.get("timeout_s", _AMAP_DEFAULT_TIMEOUT_S))
                except (TypeError, ValueError):
                    timeout_s = _AMAP_DEFAULT_TIMEOUT_S
                channel = AmapChannel(
                    family,
                    timeout_s=timeout_s,
                    breaker=breaker if breaker is not None else CircuitBreaker(failure_threshold=3, cooldown_s=60.0),
                    clock=clock,
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 —— SearchChainUnavailable/AmapLoadError 族收口
                channel = None
        channel_box["value"] = channel
        return channel

    async def resolve(origin: GeoPoint | Mapping[str, Any], destination: GeoPoint | Mapping[str, Any]) -> int | None:
        channel = await _channel()
        if channel is None:
            return None
        origin_pt = _as_geo(origin)
        destination_pt = _as_geo(destination)
        mode = _select_mode(origin_pt, destination_pt)
        if mode not in AMAP_ROUTE_IMPLEMENTED_MODES:
            return None  # transit/walking 扩展位未实装——明确降级（零外呼）
        try:
            budget.check("amap_route")
        except TravelBudgetExhaustedError:
            return None  # 独立预算耗尽——该对降级（语义=源缺席）
        budget.record("amap_route")  # 放行才计数（物理外呼前）
        try:
            payload = await channel.route(_fmt_coord(origin_pt), _fmt_coord(destination_pt), mode=mode)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 —— AmapToolError 族/超时：单对失败=该对降级
            return None
        if not isinstance(payload, Mapping):
            return None
        return _duration_minutes(payload)

    return resolve
