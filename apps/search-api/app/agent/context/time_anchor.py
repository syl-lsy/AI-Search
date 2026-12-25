"""实时时间锚生成器（REQ-078 L1——每轮把当前时间注入系统提示词）。

背景：Agent 自身不知道当前日期——用户问「下星期一是几号/今天是几号」无法准确回答，
「最新/最近/今年」类问题无法锚定时间窗。业界主流做法=每请求注入当前时间。本模块
是该注入块的**唯一事实源**（四渲染点 + decision 语境同经 `render_time_block`）：

- **时区**：读配置 `TIMEZONE`（`common_settings.timezone`，缺省 Asia/Shanghai）；
  zoneinfo 解析失败回落 Asia/Shanghai 并走 AgentLog WARNING 告警（同值解析结果经
  lru_cache 缓存——进程内只告警一次，不刷屏）；
- **时钟可注入**：`now: Callable[[], datetime] | None`——缺省 `datetime.now(tz)`；
  naive datetime 视为配置时区本地时间，aware datetime 走 `astimezone(tz)`；
- **输出形态**：单行、分钟粒度、格式稳定（日期 + 中文星期 + HH:MM + 括号时区 + 声明句），
  提示词侧只做占位符替换（render_prompt 缺变量 fail-fast）。

分层纪律：本模块只产出**成品块字符串**，无 IO/无 DB——图内节点的纯取值拼接面
（vision_note 成品块先例）。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.config import common_settings
from app.core.logger import AgentLog

__all__ = ["DEFAULT_TIMEZONE", "render_time_block"]

#: 缺省时区（配置缺失/非法回落值；.env.example / ARCH §7 同步）
DEFAULT_TIMEZONE: str = "Asia/Shanghai"

#: 中文星期（datetime.weekday() 0=星期一）
_WEEKDAYS: tuple[str, ...] = (
    "星期一",
    "星期二",
    "星期三",
    "星期四",
    "星期五",
    "星期六",
    "星期日",
)

#: 时间锚声明句（提示词侧锚定语义——改文案须同步单测快照与 nacos-config 契约段）
_DECLARATION: str = (
    '——"今天/现在/最近/最新/下周一"等相对时间表达一律以该时间为基准推算，'
    "不要凭训练记忆猜测当前日期。"
)


@lru_cache(maxsize=16)
def _resolve_timezone(name: str) -> tuple[ZoneInfo, str]:
    """时区名 → (ZoneInfo, 展示标签)；非法/空值回落 Asia/Shanghai 并告警一次。

    缓存键=配置值（同值只解析/告警一次；热更 TIMEZONE 属 .env 重启类配置）。
    告警走 AgentLog（项目日志体系，不散落 print）。
    """
    candidate = (name or "").strip() or DEFAULT_TIMEZONE
    try:
        return ZoneInfo(candidate), candidate
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        AgentLog(
            message=(
                f"TIMEZONE 配置非法，回落缺省 {DEFAULT_TIMEZONE}：{candidate!r}"
            ),
            graph="context",
            node="time_anchor",
        ).warning()
        try:
            return ZoneInfo(DEFAULT_TIMEZONE), DEFAULT_TIMEZONE
        except Exception:  # noqa: BLE001 —— 环境缺 tzdata 时回落亦失败：抛回原异常（配置问题）
            raise exc


def render_time_block(now: Callable[[], datetime] | None = None) -> str:
    """产出当前时间锚块（单行、分钟粒度、格式稳定）。

    `now` 可注入（测试确定性；缺省 `datetime.now(tz)`）：naive datetime 按配置时区
    附 tzinfo，aware datetime 走 `astimezone(tz)` 换算到配置时区后再取日期/星期/时刻。
    """
    tz, label = _resolve_timezone(str(getattr(common_settings, "timezone", "") or ""))
    current = now() if now is not None else datetime.now(tz)
    if current.tzinfo is None:
        current = current.replace(tzinfo=tz)
    else:
        current = current.astimezone(tz)
    return (
        f"【系统注入·当前时间】{current.year:04d}-{current.month:02d}-{current.day:02d} "
        f"{_WEEKDAYS[current.weekday()]} {current.hour:02d}:{current.minute:02d}"
        f"（{label}）{_DECLARATION}"
    )
