"""memory TTL 衰减清扫（每日周期任务；memory-data-model.md §6 三段回收/状态机；
M6 批次 6 MB4——crons/__init__ 注册表占位转正）。

职责四段（§6 状态机逐边；零 LLM 零 SSE）：
- expires_at 到期 → validity=expired（**全 origin 生效**——事实本身过期）；
- current 条目置 stale：origin=extracted 且 last_accessed_at（缺省回落 created_at）
  超 stale_after_days_no_hit(90d) 未命中；或 decay 穿地板（relevance 上界 1.0 下的
  score_eff 上界 = importance×confidence×decay(age) < floor——对任意 relevance≤1
  score_eff 必穿地板，漏判方向安全）；显式/手工/编辑 origin 豁免（§6 衰减豁免逐字）；
- stale/superseded/expired ≥archive_after_days(180d) 未访问 → 迁出 store 入
  memory_archive（**原 store key + value 全量快照 + 时间列快照；无向量列；检索索引
  瘦身、数据零丢失**）+ 审计 op=archive actor=ttl_sweeper；
- pending_review 超时（ask_user_timeout_days=7d）→ 时间新者优先回落（新条 current
  清 review + 旧条 superseded_by=新条）+ 审计 op=review actor=ttl_sweeper
  reason=timeout_fallback（ADR-M5）。

红线：**物理删除唯一出口=用户显式删除/清空**（§6 钉正）——本任务零 adelete；
SQL 全参数绑定（ORM/表达式）；日志零记忆原文（只记 key/状态/计数）。

幂等可重入：每轮独立扫描「当前仍满足条件」的条目；重复执行只对剩余项重复置态
（置态幂等——同值覆写零副作用）。扫描面 = store 全量条目（asearch prefix=None，
个人量级 ≤5k，防御帽 10000）。

interval：注册表注册值 = 24h 代码常量（CronTask interval 注册期定值）；规则参数
（stale_after_days/floor/half_life/archive_after_days/ask_user_timeout_days）每轮
从 Agent Spec memory 节热更读（Nacos 热更对下轮生效——OQ-11 同口径）。
"""

import uuid as uuid_module
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Mapping

from app.core.logger import CronLog
from app.db.models import MemoryArchive, MemoryEvent
from app.db.session import get_session_factory
from app.schemas.memory import MemoryItemValue
from app.services.memory_service import (
    _DECAY_EXEMPT_ORIGINS,
    _memory_spec,
    load_spec_payload,
)

# 任务注册面常量（配置三分法：代码常量；规则参数在 Agent Spec memory 节热更）
MEMORY_TTL_SWEEP_INTERVAL_HOURS: int = 24
MEMORY_TTL_SWEEP_INTERVAL_SECONDS: int = MEMORY_TTL_SWEEP_INTERVAL_HOURS * 3600
_TASK_NAME: str = "memory_ttl_sweeper"

#: 扫描防御帽（§3.4 个人量级 ≤5k；10k=两倍热面估算，_LIST_FETCH_LIMIT 同源）
_SWEEP_SCAN_LIMIT: int = 10000

#: TTL 缺省回落（memory.ttl / memory.decay 缺键=契约初值，nacos-config.md §3）
_STALE_AFTER_DAYS_DEFAULT = 90
_ARCHIVE_AFTER_DAYS_DEFAULT = 180
_HALF_LIFE_DAYS_DEFAULT = 30.0
_DECAY_ENABLED_DEFAULT = True
_FLOOR_DEFAULT = 0.15
_ASK_USER_TIMEOUT_DAYS_DEFAULT = 7

# ---- 注册表契约适配（crons/__init__ CronTask.coroutine_factory 零参形态） ----


@dataclass
class TtlSweepResult:
    """整轮清扫汇总（分类计数；details 供测试断言 key→动作映射；扫内累加用可变
    dataclass——结果面 DTO，无并发共享面）。"""

    expired: int = 0
    staled: int = 0
    archived: int = 0
    timeout_resolved: int = 0
    details: dict[str, str] = field(default_factory=dict)


def sweep_interval_seconds(spec_payload: Mapping[str, Any] | None = None) -> int:
    """注册 interval（缺省 24h 代码常量；spec 值只为观测面参考——CronTask 注册期
    取定值，本函数供单测与未来动态化缝）。"""
    if isinstance(spec_payload, Mapping):
        node = _memory_spec(dict(spec_payload)).get("ttl")
        if isinstance(node, Mapping):
            try:
                return int(float(node.get("sweep_interval_hours", MEMORY_TTL_SWEEP_INTERVAL_HOURS)) * 3600)
            except (TypeError, ValueError):
                pass
    return MEMORY_TTL_SWEEP_INTERVAL_SECONDS


# ---- 分类纯函数（unit 层单测面） ----


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


def review_deadline_of(value: Mapping[str, Any]) -> datetime | None:
    """pending_review 审批 deadline 读取（非 pending/无 review/不可解析 → None）。"""
    if not isinstance(value, Mapping) or value.get("validity") != "pending_review":
        return None
    review = value.get("review")
    if not isinstance(review, Mapping):
        return None
    return _parse_dt(review.get("deadline"))


def classify_entry(
    value: Mapping[str, Any],
    *,
    created_at: datetime,
    now: datetime,
    spec: Mapping[str, Any] | None = None,
) -> str | None:
    """单条目状态机分类（仅 current 条目参与置态；返回 expired|stale|None）。"""
    if not isinstance(value, Mapping) or value.get("validity") != "current":
        return None
    # 硬到期（全 origin 生效——事实本身过期）
    expires_at = _parse_dt(value.get("expires_at"))
    if expires_at is not None and expires_at <= now:
        return "expired"
    origin = str(value.get("origin", ""))
    memory_node = _memory_spec(dict(spec) if isinstance(spec, Mapping) else {})
    ttl_raw = memory_node.get("ttl")
    ttl_node: Mapping[str, Any] = ttl_raw if isinstance(ttl_raw, Mapping) else {}
    stale_after_days = float(ttl_node.get("stale_after_days_no_hit", _STALE_AFTER_DAYS_DEFAULT))
    anchor = _parse_dt(value.get("last_accessed_at")) or created_at
    if origin == "extracted" and (now - anchor) >= timedelta(days=stale_after_days):
        return "stale"  # 90d 未命中（extracted 专属——§6）
    # decay 穿地板：显式/手工/编辑豁免（§6 衰减豁免逐字）；relevance 上界 1.0 下
    # score_eff 上界 < floor → 对任意 relevance 必穿（漏判方向安全）
    decay_raw = memory_node.get("decay")
    decay_node: Mapping[str, Any] = decay_raw if isinstance(decay_raw, Mapping) else {}
    decay_enabled = bool(decay_node.get("enabled", _DECAY_ENABLED_DEFAULT))
    if decay_enabled and origin not in _DECAY_EXEMPT_ORIGINS:
        half_life = float(decay_node.get("half_life_days", _HALF_LIFE_DAYS_DEFAULT))
        floor = float(decay_node.get("floor", _FLOOR_DEFAULT))
        age_days = max((now - anchor).total_seconds() / 86400.0, 0.0)
        decay = 2.0 ** (-age_days / half_life) if half_life > 0 else 0.0
        upper = float(value.get("importance", 0.0)) * float(value.get("confidence", 0.0)) * decay
        if upper < floor:
            return "stale"
    return None


def should_archive(
    value: Mapping[str, Any], *, anchor: datetime, now: datetime, archive_after_days: float
) -> bool:
    """归档资格：validity ∈ {stale, superseded, expired} 且 ≥archive_after_days 未访问
    （current 永不归档——三段回收，§6）。"""
    if not isinstance(value, Mapping):
        return False
    if value.get("validity") not in ("stale", "superseded", "expired"):
        return False
    return (now - anchor) >= timedelta(days=archive_after_days)


# ---- 主流程（真 store/真库面；store/session_factory 注入缝——integration 假嵌入直驱） ----


async def run_memory_ttl_sweep(
    *,
    store: Any = None,
    session_factory: Callable[[], Any] | None = None,
    spec_provider: Any = load_spec_payload,
    now: datetime | None = None,
) -> TtlSweepResult:
    """整轮清扫：store 全量条目扫描 → 分类 → 置态/归档/超时回落 → 审计。

    零物理删除（用户显式操作是唯一物理删除出口）；审计失败仅告警不阻断置态
    （ADR-M1 补偿语义同 memory_service._record_event）。
    """
    now = now or datetime.now(UTC)
    spec = spec_provider() if spec_provider is not None else {}
    spec = spec if isinstance(spec, Mapping) else {}
    memory_node = _memory_spec(dict(spec))
    decay_raw = memory_node.get("decay")
    decay_node: Mapping[str, Any] = decay_raw if isinstance(decay_raw, Mapping) else {}
    ttl_raw = memory_node.get("ttl")
    ttl_node: Mapping[str, Any] = ttl_raw if isinstance(ttl_raw, Mapping) else {}
    archive_after_days = float(decay_node.get("archive_after_days", _ARCHIVE_AFTER_DAYS_DEFAULT))
    if store is None:
        from app.dependencies import get_store  # noqa: PLC0415

        store = get_store()
    factory = session_factory or get_session_factory()

    result = TtlSweepResult()
    # 全量扫描 = 枚举用户 memories namespace（alist_namespaces prefix+suffix 双界——
    # profile 域不参与 TTL）+ 逐 namespace asearch（asearch prefix 为位置必选参，
    # 无「全 namespace」形态——锁定版 3.2.1 API 面）
    namespaces = await store.alist_namespaces(
        prefix=("users",), suffix=("memories",), limit=_SWEEP_SCAN_LIMIT
    )
    items: list[Any] = []
    for namespace in namespaces:
        items.extend(await store.asearch(tuple(namespace), limit=_SWEEP_SCAN_LIMIT))
    pending_timeout_scan: list[tuple[Any, datetime]] = []
    for item in items:
        namespace = tuple(item.namespace)
        if len(namespace) != 3 or namespace[0] != "users" or namespace[2] != "memories":
            continue  # 防御：非 memories 域不参与 TTL
        user_id = str(namespace[1])
        value = dict(item.value) if isinstance(item.value, dict) else {}
        # pending_review 超时回落（时间新者优先——ADR-M5；timeout_days 缺省 7d 合同值，
        # deadline 为 review 态写入时点+timeout_days 的持久值——以 deadline 判定）
        deadline = review_deadline_of(value)
        if deadline is not None:
            pending_timeout_scan.append((item, deadline))
            continue
        transition = classify_entry(
            value, created_at=item.created_at, now=now, spec=spec
        )
        if transition is not None:
            await _apply_transition(
                store, factory, item, user_id, transition, now, ttl_node, decay_node
            )
            if transition == "expired":
                result.expired += 1
                result.details[str(item.key)] = "expired"
            else:
                result.staled += 1
                result.details[str(item.key)] = "stale"
            continue
        anchor = _parse_dt(value.get("last_accessed_at")) or item.updated_at
        if should_archive(value, anchor=anchor, now=now, archive_after_days=archive_after_days):
            await _archive_entry(store, factory, item, user_id, now)
            result.archived += 1
            result.details[str(item.key)] = "archived"
    for item, deadline in pending_timeout_scan:
        if deadline > now:
            continue
        await _resolve_timeout(store, factory, item, now)
        result.timeout_resolved += 1
        result.details[str(item.key)] = "timeout_fallback"
    total = result.expired + result.staled + result.archived + result.timeout_resolved
    CronLog(
        message=(
            f"memory TTL 清扫完成：expired={result.expired} staled={result.staled} "
            f"archived={result.archived} timeout_resolved={result.timeout_resolved}"
        ),
        task=_TASK_NAME,
        total=total,
        ok=total,
    ).info()
    return result


async def _apply_transition(
    store: Any,
    factory: Callable[[], Any],
    item: Any,
    user_id: str,
    transition: str,
    now: datetime,
    ttl_node: Mapping[str, Any],
    decay_node: Mapping[str, Any],
) -> None:
    """置 expired/stale（原位保留可秒级 restore——三段回收，零物理删除）。"""
    before = dict(item.value)
    flipped = MemoryItemValue.model_validate(before).model_copy(
        update={"validity": transition}
    )
    flipped = MemoryItemValue.model_validate(
        flipped.model_dump(mode="json", exclude_none=True)
    )
    after = flipped.model_dump(mode="json", exclude_none=True)
    await store.aput(tuple(item.namespace), str(item.key), after)
    await _record_event(
        factory,
        user_id=user_id,
        memory_key=str(item.key),
        op="invalidate",
        before=before,
        after=after,
        reason=f"ttl_sweeper {transition}（expires_at/no_hit/floor 判据，零原文）",
    )


async def _archive_entry(
    store: Any,
    factory: Callable[[], Any],
    item: Any,
    user_id: str,
    now: datetime,
) -> None:
    """迁出 store 入 memory_archive（原 key/value/时间列全量快照；无向量列）。"""
    value = dict(item.value)
    async with factory() as session:
        session.add(
            MemoryArchive(
                memory_key=item.key,
                user_id=user_id,
                value=value,
                created_at=item.created_at,
                updated_at=item.updated_at,
                last_accessed_at=_parse_dt(value.get("last_accessed_at")),
                archived_at=now,
            )
        )
        await session.commit()
    await store.adelete(tuple(item.namespace), str(item.key))  # 迁出（非删除语义——快照在档）
    await _record_event(
        factory,
        user_id=user_id,
        memory_key=str(item.key),
        op="archive",
        before=value,
        after=None,
        reason="ttl_sweeper archive（≥archive_after_days 未访问迁出，restore 可回植）",
    )


async def _resolve_timeout(
    store: Any,
    factory: Callable[[], Any],
    item: Any,
    now: datetime,
) -> None:
    """pending_review 超时回落（时间新者优先）：新条 current 清 review + 旧条
    superseded_by=新条；审计 op=review reason=timeout_fallback（ADR-M5）。"""
    ns = tuple(item.namespace)
    value = dict(item.value)
    review = value.get("review") or {}
    old_key = str(review.get("against") or "")
    # 新条 → current（清 review）
    flipped_new = MemoryItemValue.model_validate(value).model_copy(
        update={"validity": "current", "review": None}
    )
    flipped_new = MemoryItemValue.model_validate(
        flipped_new.model_dump(mode="json", exclude_none=True)
    )
    new_dict = flipped_new.model_dump(mode="json", exclude_none=True)
    await store.aput(ns, str(item.key), new_dict)
    await _record_event(
        factory,
        user_id=_ns_user(ns),
        memory_key=str(item.key),
        op="review",
        before=value,
        after=new_dict,
        reason="timeout_fallback（超时回落时间新者优先）",
    )
    # 旧条 → superseded（时间线翻转）
    if old_key:
        old_item = await store.aget(ns, old_key)
        if old_item is not None:
            old_before = dict(old_item.value)
            flipped_old = MemoryItemValue.model_validate(old_before).model_copy(
                update={"validity": "superseded", "superseded_by": item.key}
            )
            flipped_old = MemoryItemValue.model_validate(
                flipped_old.model_dump(mode="json", exclude_none=True)
            )
            old_after = flipped_old.model_dump(mode="json", exclude_none=True)
            await store.aput(ns, old_key, old_after)
            await _record_event(
                factory,
                user_id=_ns_user(ns),
                memory_key=old_key,
                op="review",
                before=old_before,
                after=old_after,
                reason=f"timeout_fallback（superseded_by={item.key}）",
            )


def _ns_user(namespace: tuple[str, ...]) -> str:
    return str(namespace[1]) if len(namespace) == 3 else ""


async def _record_event(
    factory: Callable[[], Any],
    *,
    user_id: str,
    memory_key: str,
    op: str,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    reason: str,
) -> None:
    """memory_events 审计（best-effort：失败仅告警不阻断置态——补偿语义）。"""
    try:
        async with factory() as session:
            session.add(
                MemoryEvent(
                    user_id=uuid_module.UUID(user_id),
                    memory_key=uuid_module.UUID(memory_key),
                    op=op,
                    actor="ttl_sweeper",
                    before=before,
                    after=after,
                    reason=reason,
                )
            )
            await session.commit()
    except Exception as exc:  # noqa: BLE001 —— 审计失败仅告警
        CronLog(
            message=f"memory_events 审计写入失败（ttl_sweeper）——置态保留：{type(exc).__name__}",
            task=_TASK_NAME,
        ).warning(exc)


async def run_memory_ttl_sweep_task() -> None:
    """注册表契约适配（零参工厂）：生产装配走进程单例 store/session factory。"""
    await run_memory_ttl_sweep()


__all__ = [
    "MEMORY_TTL_SWEEP_INTERVAL_SECONDS",
    "TtlSweepResult",
    "classify_entry",
    "review_deadline_of",
    "run_memory_ttl_sweep",
    "run_memory_ttl_sweep_task",
    "should_archive",
    "sweep_interval_seconds",
]
